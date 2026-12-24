"""Encrypted files in the per-user config folder: the shared helpers of the Garmin login (QoL-23, D-W260) and the
Google calendar login (QoL-21, docs/sync.md#login, D-W318).

- **The folder guards** (``check_folder``): a secret file is never kept inside the app folder, an athlete's data folder
  or a OneDrive folder (only an unusual ``ALEX_PLANNER_CONFIG_DIR`` can put it there).
- **The password store** (``keyring``: Windows Credential Manager, macOS Keychain, Linux Secret Service): one entry per
  secret file, service ``ALEX Planner``, holding 32 random bytes (the base key). Each user of this module names its own
  entry (Garmin: the athlete id; Google: ``google:<athlete id>``), so forgetting one login never drops another.
- **The cipher** (``fernet``): Fernet (AES with an integrity check) with a key derived by HKDF-SHA256 from the base key
  and an ``info`` label naming what the file is and whose (a file copied into another athlete's folder doesn't open).
- **Sealed JSON files** (``write_sealed`` / ``read_sealed``): a JSON header ``{kind, v, owner, mode: "key", data}``,
  ``data`` being the Fernet token of a JSON object that repeats ``owner``. Used by the Google files; the Garmin file
  keeps its own format (it also has a password mode) on the same primitives.

**Fail closed.** A file that doesn't open is never used (``SecretError("unreadable")``); nothing irreplaceable is
behind a key: the answer is always "log in again".
"""
from __future__ import annotations

import base64
import json
import os
import secrets
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Union

from alex.messages import msg as _m
from alex.store import APP_DIR, atomic_write

SERVICE = "ALEX Planner"                    # the password store's service name; the user name is the entry's own
ONEDRIVE_ENV = ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")


class FolderRefused(Exception):
    """The folder resolves inside a data folder, the app folder or OneDrive (the guards of
    architecture.md#athletes-and-logins)."""


class NoStore(Exception):
    """No usable password store, or it didn't keep the key. ``why``: ``missing`` (no store), ``refused`` (it raised
    ``exc_name``), ``not_kept`` (it answered, but the key read back differs)."""

    def __init__(self, why: str, exc_name: str = ""):
        super().__init__(why)
        self.why = why
        self.exc_name = exc_name


class SecretError(Exception):
    """Why a sealed file can't be used: ``missing`` (no file) or ``unreadable`` (another owner's, a lost key, damaged)."""

    def __init__(self, kind: str, message: str = ""):
        super().__init__(message or kind)
        self.kind = kind


# ============================================================================= guards
def _norm(p: Union[str, Path]) -> str:
    try:
        text = str(Path(os.path.expanduser(str(p))).resolve())
    except OSError:
        text = os.path.abspath(os.path.expanduser(str(p)))
    return os.path.normcase(os.path.normpath(text))


def _inside(child: Union[str, Path], parent: Union[str, Path]) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p.rstrip("\\/") + os.sep)


def onedrive_folders(env: Optional[Dict[str, str]] = None) -> list:
    env = os.environ if env is None else env
    return [env[k] for k in ONEDRIVE_ENV if env.get(k)]


def check_folder(folder: Union[str, Path], data_folders: Iterable[Union[str, Path]] = (),
                 what: str = "The Garmin login") -> None:
    """Refuse a secret folder inside any athlete's data folder, the app folder or a OneDrive folder. ``what`` names the
    secret in the message. Raises ``FolderRefused``."""
    words = {"The Garmin login": _m("secret_file.what.garmin_login", "The Garmin login"),
             "The Google login": _m("secret_file.what.google_login", "The Google login"),
             "The Google client file": _m("secret_file.what.google_client", "The Google client file"),
             "The login": _m("secret_file.what.login", "The login")}
    name = words.get(what, what)                     # QoL-17: coded, so the UI says it in its language
    if _inside(folder, APP_DIR):
        raise FolderRefused(_m("secret_file.in_app_folder", "{what} can't be kept inside the app folder: nothing was "
                               "saved.", what=name))
    for d in data_folders:
        if d and _inside(folder, d):
            raise FolderRefused(_m("secret_file.in_data_folder", "{what} can't be kept inside a data folder (it may be "
                                   "synced or shared): nothing was saved.", what=name))
    for d in onedrive_folders():
        if _inside(folder, d):
            raise FolderRefused(_m("secret_file.in_onedrive", "{what} can't be kept in a OneDrive folder: nothing was "
                                   "saved. Set ALEX_PLANNER_CONFIG_DIR to a folder outside OneDrive.", what=name))


# ============================================================================= the password store
def _keyring():
    import keyring
    return keyring


def store_available() -> bool:
    """Is there a usable password store (not keyring's ``fail`` / ``null`` backends)?"""
    try:
        kr = _keyring().get_keyring()
    except Exception:
        return False
    bad = ("keyring.backends.fail", "keyring.backends.null")
    backends = getattr(kr, "backends", None)              # a chainer: usable when one of its backends is
    if backends is not None:
        return any(not type(b).__module__.startswith(bad) for b in backends)
    return not type(kr).__module__.startswith(bad)


def store_get(user: str) -> Optional[bytes]:
    """The 32-byte base key of the entry ``SERVICE`` / ``user``, or None (no entry, no store, a damaged value)."""
    try:
        v = _keyring().get_password(SERVICE, user)
    except Exception:
        return None
    if not v:
        return None
    try:
        raw = base64.urlsafe_b64decode(v.encode("ascii"))
    except (ValueError, UnicodeError):
        return None
    return raw if len(raw) == 32 else None


def store_new(user: str) -> bytes:
    """A new random base key, saved in the entry ``SERVICE`` / ``user`` and read back. Raises ``NoStore``."""
    if not store_available():
        raise NoStore("missing")
    raw = secrets.token_bytes(32)
    try:
        _keyring().set_password(SERVICE, user, base64.urlsafe_b64encode(raw).decode("ascii"))
    except Exception as e:
        raise NoStore("refused", type(e).__name__) from None
    if store_get(user) != raw:
        raise NoStore("not_kept")
    return raw


def store_delete(user: str) -> bool:
    try:
        _keyring().delete_password(SERVICE, user)
        return True
    except Exception:                    # no entry, or no store: nothing to delete
        return False


def store_has(user: str) -> bool:
    return store_get(user) is not None


# ============================================================================= the cipher
def fernet(base: bytes, info: str):
    """Fernet over HKDF-SHA256(``base``, info=``info``): the label binds the key to what the file is and whose."""
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info.encode("utf-8")).derive(base)
    return Fernet(base64.urlsafe_b64encode(key))


# ============================================================================= sealed JSON files
def _header(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"mode": "unreadable"}
    return data if isinstance(data, dict) else {"mode": "unreadable"}


def write_sealed(path: Union[str, Path], *, kind: str, owner: str, store_user: str, info: str,
                 payload: Dict[str, Any], data_folders: Iterable[Union[str, Path]] = (), what: str = "The login",
                 version: int = 1) -> None:
    """Encrypt ``payload`` (a JSON object) with the base key of ``store_user`` (made when missing; ``NoStore`` without a
    store) and save it at ``path`` (its folder must pass ``check_folder``; written atomically)."""
    path = Path(path)
    check_folder(path.parent, data_folders, what)
    base = store_get(store_user) or store_new(store_user)
    blob = json.dumps({"owner": owner, "payload": payload}, ensure_ascii=False).encode("utf-8")
    header = {"kind": kind, "v": version, "owner": owner, "mode": "key",
              "data": fernet(base, info).encrypt(blob).decode("ascii")}
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, (json.dumps(header, indent=1) + "\n").encode("utf-8"))


def read_sealed(path: Union[str, Path], *, kind: str, owner: str, store_user: str, info: str) -> Dict[str, Any]:
    """The payload of a sealed file. Raises ``SecretError`` (``missing``, ``unreadable``): fail closed."""
    from cryptography.fernet import InvalidToken
    h = _header(Path(path))
    if h is None:
        raise SecretError("missing", "no saved file")
    if h.get("kind") != kind or h.get("owner") != owner or h.get("mode") != "key":
        raise SecretError("unreadable", "this file isn't this owner's")
    base = store_get(store_user)
    if base is None:
        raise SecretError("unreadable", "the key of this file isn't in the password store")
    try:
        plain = json.loads(fernet(base, info).decrypt(str(h.get("data", "")).encode("ascii")).decode("utf-8"))
    except (InvalidToken, ValueError, UnicodeError):
        raise SecretError("unreadable", "the key doesn't open this file") from None
    if not isinstance(plain, dict) or plain.get("owner") != owner or not isinstance(plain.get("payload"), dict):
        raise SecretError("unreadable", "this file isn't this owner's")
    return plain["payload"]


def remove_file(path: Union[str, Path]) -> bool:
    try:
        Path(path).unlink()
        return True
    except FileNotFoundError:
        return False
