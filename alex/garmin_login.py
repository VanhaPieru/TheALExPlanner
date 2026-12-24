"""The Garmin login of an athlete on this PC, encrypted (QoL-23, docs/architecture.md#athletes-and-logins; D-W242,
D-W260).

Where: ``<config>/garmin/<athlete id>/`` (``athletes.token_folder``): derived from the athlete's id, never stored, never
in a data folder, the app folder or OneDrive (``check_folder``). Two files:

- ``garmin_login.enc``: python-garminconnect's own token text, encrypted with Fernet (AES with an integrity check). The
  Fernet key is derived (HKDF-SHA256) from a base key and the athlete id, so a file copied into another athlete's
  folder, to another PC or to another Windows user doesn't open. The base key is either 32 random bytes kept in the
  system's password store (``keyring``: Windows Credential Manager, macOS Keychain, Linux Secret Service; entry
  ``ALEX Planner`` / the athlete id), or, when the athlete has a Garmin password, derived from it with scrypt (salt in
  the file) and kept nowhere.
- ``account.json``: the Garmin display name and full name seen at the last login (status shows it; no Garmin call).

**Fail closed.** A file that doesn't open (another athlete's, a forgotten password, a lost key) is never used: the
answer is "log in to Garmin again", which replaces the file. Nothing irreplaceable is behind the key.

**Development and tests.** ``ALEX_GARMIN_TOKENSTORE`` (or a CLI's ``--tokenstore``) names one plain token folder that
python-garminconnect reads and writes itself, as before profiles; ``Tokens.encrypted`` is then False.

The workbook tool's old token folder in the home folder is never read or written (D-W244).
"""
from __future__ import annotations

import base64
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple, Union

from alex import secret_file as SF
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.store import atomic_write

SERVICE = SF.SERVICE                        # the password store entry: service, user = the athlete id
LOGIN_FILE = "garmin_login.enc"
ACCOUNT_FILE = "account.json"
FILE_KIND = "alex-garmin-login"
FILE_VERSION = 1
PLAIN_TOKEN_FILE = "garmin_tokens.json"     # python-garminconnect 0.3.x's file in a plain (development) token folder
TOKENSTORE_ENV = "ALEX_GARMIN_TOKENSTORE"   # development and tests: one plain token folder for every athlete
ONEDRIVE_ENV = SF.ONEDRIVE_ENV
#: scrypt cost for a password-derived key (~0.1 s, 32 MB); the tests lower it.
SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1


@dataclass(frozen=True)
class Tokens:
    """One Garmin token folder and whose it is. ``encrypted``: the athlete's ``garmin_login.enc`` (the app's normal
    case); else a plain development folder python-garminconnect handles itself (``ALEX_GARMIN_TOKENSTORE``)."""
    folder: Path
    athlete_id: Optional[str] = None
    athlete_name: str = ""
    encrypted: bool = True
    data_folders: Tuple[str, ...] = ()      # every athlete's data folder on this PC (for the guards below)

    @property
    def key(self) -> str:
        return os.path.normcase(os.path.normpath(str(self.folder)))

    @property
    def login_file(self) -> Path:
        return self.folder / LOGIN_FILE

    @property
    def account_file(self) -> Path:
        return self.folder / ACCOUNT_FILE

    @property
    def who(self) -> str:
        return self.athlete_name or "this athlete"


class LoginError(Exception):
    """Why a saved login can't be used. ``kind``: ``missing`` (no file), ``locked`` (a password is needed),
    ``wrong_password``, ``unreadable`` (another athlete's file, a lost key, a damaged file), ``no_store`` (no password
    store on this PC: a password is required)."""

    def __init__(self, kind: str, message: str = ""):
        super().__init__(message or kind)
        self.kind = kind


class FolderRefused(Exception):
    """The token folder resolves inside a data folder, the app folder or OneDrive."""


def env_tokens(athlete_id: Optional[str] = None, athlete_name: str = "") -> Optional[Tokens]:
    """``ALEX_GARMIN_TOKENSTORE`` as a plain token folder, or None when it isn't set."""
    v = os.environ.get(TOKENSTORE_ENV)
    if not v:
        return None
    return Tokens(Path(v).expanduser(), athlete_id, athlete_name, encrypted=False)


# ============================================================================= guards and the password store
# The shared helpers live in ``alex/secret_file.py`` (QoL-21 G2: the Google login uses them too); the names stay here.
FolderRefused = SF.FolderRefused
_norm = SF._norm
_inside = SF._inside
onedrive_folders = SF.onedrive_folders
_keyring = SF._keyring
store_available = SF.store_available
store_delete = SF.store_delete
store_has = SF.store_has
_store_get = SF.store_get


def check_folder(folder: Union[str, Path], data_folders: Iterable[Union[str, Path]] = ()) -> None:
    """Refuse a token folder inside any athlete's data folder, the app folder or a OneDrive folder (only an unusual
    ``ALEX_PLANNER_CONFIG_DIR`` can put it there). Raises ``FolderRefused``."""
    SF.check_folder(folder, data_folders, "The Garmin login")


def _store_new(athlete_id: str) -> bytes:
    try:
        return SF.store_new(athlete_id)
    except SF.NoStore as e:
        if e.why == "refused":
            raise LoginError("no_store", _m("garmin_login.store_refused", "The password store refused the key "
                                            "({error}): give this Garmin login a password.", error=e.exc_name)) from None
        if e.why == "not_kept":
            raise LoginError("no_store", _m("garmin_login.store_not_kept", "The password store didn't keep the key: "
                                            "give this Garmin login a password.")) from None
        raise LoginError("no_store", _m("garmin_login.no_store", "This PC has no password store: give this Garmin "
                                        "login a password.")) from None


# ============================================================================= the file
def _fernet(base: bytes, athlete_id: str):
    return SF.fernet(base, "alex-garmin-login:" + athlete_id)


def _scrypt(password: str, salt: bytes, n: int) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    return Scrypt(salt=salt, length=32, n=n, r=SCRYPT_R, p=SCRYPT_P).derive(password.encode("utf-8"))


def _header(tokens: Tokens) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(tokens.login_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"mode": "unreadable"}
    return data if isinstance(data, dict) else {"mode": "unreadable"}


def has_login(tokens: Tokens) -> bool:
    return tokens.login_file.is_file()


def file_mode(tokens: Tokens) -> Optional[str]:
    """``key`` (a key in the password store), ``password``, ``unreadable`` (not this athlete's file, or damaged), or
    None (no saved login). Reads the header only: whether the file really opens is known when it is decrypted."""
    h = _header(tokens)
    if h is None:
        return None
    mode = h.get("mode")
    if h.get("kind") != FILE_KIND or mode not in ("key", "password") or h.get("athlete") != (tokens.athlete_id or ""):
        return "unreadable"
    if mode == "key" and not store_has(tokens.athlete_id or ""):
        return "unreadable"                     # the key is gone (another PC, a cleared store): log in again
    return mode


def read_text(tokens: Tokens, password: Optional[str] = None) -> str:
    """The token text, decrypted. Raises ``LoginError`` (missing, locked, wrong_password, unreadable)."""
    from cryptography.fernet import InvalidToken
    h = _header(tokens)
    if h is None:
        raise LoginError("missing", _m("garmin_login.missing", "no saved Garmin login"))
    aid = tokens.athlete_id or ""
    if h.get("kind") != FILE_KIND or h.get("athlete") != aid or h.get("mode") not in ("key", "password"):
        raise LoginError("unreadable", _m("garmin_login.other_athlete", "this login file isn't this athlete's"))
    if h["mode"] == "password":
        if not password:
            raise LoginError("locked", _m("garmin_login.locked", "the Garmin login has a password"))
        try:
            base = _scrypt(password, base64.b64decode(h["salt"]), int(h.get("n") or SCRYPT_N))
        except (KeyError, ValueError, TypeError):
            raise LoginError("unreadable", _m("garmin_login.damaged", "damaged login file")) from None
        bad = LoginError("wrong_password", _m("garmin_login.wrong_password", "wrong password"))
    else:
        base = _store_get(aid)
        if base is None:
            raise LoginError("unreadable", _m("garmin_login.key_missing",
                                              "the key of this login isn't in the password store"))
        bad = LoginError("unreadable", _m("garmin_login.key_wrong", "the key doesn't open this login"))
    try:
        plain = json.loads(_fernet(base, aid).decrypt(str(h.get("data", "")).encode("ascii")).decode("utf-8"))
    except (InvalidToken, ValueError, UnicodeError):
        raise bad from None
    if not isinstance(plain, dict) or plain.get("athlete") != aid or not isinstance(plain.get("tokens"), str):
        raise LoginError("unreadable", _m("garmin_login.other_athlete", "this login file isn't this athlete's"))
    return plain["tokens"]


def write_text(tokens: Tokens, text: str, password: Optional[str] = None,
               data_folders: Iterable[Union[str, Path]] = ()) -> str:
    """Encrypt and save the token text: with ``password`` (scrypt; any key in the store is deleted), else with the
    athlete's key in the password store (made when missing; ``LoginError("no_store")`` without a store). Returns the
    mode. The folder must pass ``check_folder``."""
    aid = tokens.athlete_id or ""
    if not aid:
        raise LoginError("unreadable", _m("garmin_login.no_athlete", "no athlete for this login"))
    check_folder(tokens.folder, data_folders)
    header: Dict[str, Any] = {"kind": FILE_KIND, "v": FILE_VERSION, "athlete": aid}
    if password:
        salt = secrets.token_bytes(16)
        base = _scrypt(password, salt, SCRYPT_N)
        header.update(mode="password", salt=base64.b64encode(salt).decode("ascii"), n=SCRYPT_N)
    else:
        base = _store_get(aid) or _store_new(aid)
        header["mode"] = "key"
    blob = json.dumps({"athlete": aid, "tokens": text}).encode("utf-8")
    header["data"] = _fernet(base, aid).encrypt(blob).decode("ascii")
    tokens.folder.mkdir(parents=True, exist_ok=True)
    atomic_write(tokens.login_file, (json.dumps(header, indent=1) + "\n").encode("utf-8"))
    if password:
        store_delete(aid)                # a password-locked login keeps nothing in the store
    return header["mode"]


def forget(tokens: Tokens) -> None:
    """Remove ``garmin_login.enc``, ``account.json`` and the password store entry (nothing else), then the athlete's
    login folder if that left it empty (a folder that still holds anything else stays)."""
    for p in (tokens.login_file, tokens.account_file):
        try:
            p.unlink()
        except FileNotFoundError:
            pass
    try:
        tokens.folder.rmdir()            # only ever removes an empty folder
    except OSError:
        pass
    if tokens.athlete_id:
        store_delete(tokens.athlete_id)


# ============================================================================= account.json
def read_account(tokens: Optional[Tokens]) -> Optional[str]:
    """The Garmin display name saved at the last login, or None. A local file: never a Garmin call."""
    if tokens is None:
        return None
    try:
        data = json.loads(tokens.account_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    v = data.get("display_name") if isinstance(data, dict) else None
    return v if isinstance(v, str) and v else None


def write_account(tokens: Tokens, display_name: Optional[str], full_name: Optional[str], now: str,
                  data_folders: Iterable[Union[str, Path]] = ()) -> None:
    if not display_name:
        return
    try:
        old = json.loads(tokens.account_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    if isinstance(old, dict) and old.get("display_name") == display_name and old.get("full_name") == full_name:
        return
    check_folder(tokens.folder, data_folders)
    tokens.folder.mkdir(parents=True, exist_ok=True)
    data = {"display_name": display_name, "full_name": full_name, "saved": now}
    atomic_write(tokens.account_file, (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
