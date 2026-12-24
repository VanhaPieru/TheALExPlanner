"""The Google calendar login and REST calls (QoL-21 G2, docs/sync.md#google-facts-and-sources, #login,
#life-of-the-calendar, #google-calendar; D-W317, D-W318, D-W330). Plain ``requests``, no Google library.

**The OAuth client** (``save_client`` / ``load_client`` / ``remove_client``): the "Desktop app" client JSON the user
downloads from Google Cloud, one per PC, shared by every athlete: ``<config>/google/client.enc``, encrypted with its own
password-store entry (``ALEX Planner`` / ``google:client``). Only ``client_id`` and ``client_secret`` are kept; the
endpoints are always Google's own (a ``token_uri`` in the file is required but never used, so a doctored file can't send
a sign-in elsewhere).

**The login** (``start_login`` → the browser → ``handle_callback``): PKCE S256, a random ``state`` kept in memory for
10 minutes and used once, the redirect to the app's own port (``http://127.0.0.1:<port>/api/google/callback``),
``access_type=offline`` and ``prompt=consent`` so a refresh token always comes back. The answer's ``scope`` must hold
``calendar.app.created`` (the user may untick it); the email of the ``id_token`` names the account. The refresh token, the
scopes and the email go to ``<config>/google/<athlete id>/google_login.enc`` (entry ``google:<athlete id>``). A login
is saved for the athlete it was started for, and only while that athlete is open: an athlete switch cancels every
login in progress (``reset``, run by the switch), so Google's answer after a switch is refused as "old or already
used" and nothing is saved (the safe side, review m3).

**Access tokens** (1 h) live in memory only (``_access``), refreshed when needed. A refresh answered ``invalid_grant``
(revoked, a 7-day Testing token, unused 6 months), a 401 after a fresh token, or 403 ``insufficientPermissions``
revokes the stored login at Google (best effort, as *Disconnect*) and forgets it: ``GoogleError("reconnect")``,
*Connect to Google again*. Nothing here ever logs in or
retries a login by itself.

**The REST calls** (``Client``): ``calendars`` get / insert / patch / delete and ``events`` list (paged) / insert /
update (``If-Match``) / delete; a 429 or 403 ``rateLimitExceeded`` / ``userRateLimitExceeded`` waits 2 s and retries
that call once (sync.md#comparing-and-applying), then ``GoogleError("rate_limited")``. Any other HTTP error is
``GoogleError("http")`` with ``status`` and ``reason`` (the sync decides what a 404, 409, 410 or 412 means). No network:
``GoogleError("offline")``.

Tests give a ``session`` (``tests/fakes.py`` ``FakeGoogle``) to ``Client`` / ``handle_callback`` / ``disconnect``, or
``set_transport``; ``tests/conftest.py`` fails any test whose code reaches Google for real.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from alex import messages
from alex import secret_file as SF
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)

SCOPE_CALENDAR = "https://www.googleapis.com/auth/calendar.app.created"
SCOPES = (SCOPE_CALENDAR, "openid", "email")
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/calendar/v3"
CALLBACK_PATH = "/api/google/callback"

GOOGLE_DIR = "google"                       # <config>/google/
CLIENT_FILE = "client.enc"                  # <config>/google/client.enc: the OAuth desktop client, one per PC
LOGIN_FILE = "google_login.enc"             # <config>/google/<athlete id>/google_login.enc
CLIENT_KIND = "alex-google-client"
LOGIN_KIND = "alex-google-login"
CLIENT_STORE_USER = "google:client"         # password-store entries (service ``ALEX Planner``)
LOGIN_STORE_PREFIX = "google:"              # + the athlete id

FLOW_TTL_S = 10 * 60                        # a started login waits this long for Google's answer
FLOWS_MAX = 16
TIMEOUT_S = 30
RATE_WAIT_S = 2.0
TOKEN_MARGIN_S = 60                         # refresh an access token this long before it expires
RATE_REASONS = ("rateLimitExceeded", "userRateLimitExceeded")

MSG_OFFLINE = _m("google_cal.offline", "Can't reach Google. Nothing was changed.")
MSG_NO_ANSWER = _m("google_cal.no_answer", "Google didn't answer in time: it may have made the change or not. Try again.")
MSG_RECONNECT = _m("google_cal.reconnect", "The Google login has expired or was removed: connect to Google again.")
MSG_NOT_SET_UP = _m("google_cal.not_set_up",
                    "Google isn't set up on this PC: choose the Desktop app client file first.")
MSG_NOT_CONNECTED = _m("google_cal.not_connected", "Not connected to Google: connect to Google first.")
MSG_NO_STORE = _m("google_cal.no_store",
                  "This PC has no password store, so the Google login can't be kept safely: Google is off.")
MSG_BAD_CLIENT = _m("google_cal.bad_client", "This is not a Desktop app client file.")
MSG_SCOPE = _m("google_cal.scope", "Allow ALEX Planner to make its own calendars, then try again.")
MSG_STATE = _m("google_cal.state", "This sign-in is old or was already used: press Connect to Google again.")
MSG_DENIED = _m("google_cal.denied", "The sign-in was cancelled at Google: nothing was connected.")
MSG_RATE = _m("google_cal.rate_limited", "Google asks to slow down: wait a minute and try again.")


class GoogleError(Exception):
    """Why a Google step can't go on. ``kind``: ``not_set_up``, ``bad_client``, ``no_store``, ``folder_refused``,
    ``athlete``, ``not_connected``, ``reconnect`` (the stored login was forgotten), ``state``, ``denied``, ``scope``,
    ``token`` (Google refused the code), ``offline``, ``rate_limited``, ``http`` (``status``, ``reason``). ``maybe_done``:
    the request was sent and its answer never came, so Google may have done it."""

    def __init__(self, kind: str, message: str = "", status: Optional[int] = None, reason: str = "",
                 maybe_done: bool = False):
        super().__init__(message or kind)
        self.kind = kind
        self.message = message or kind
        self.status = status
        self.reason = reason
        self.maybe_done = maybe_done


@dataclass(frozen=True)
class OAuthClient:
    client_id: str
    client_secret: str


@dataclass(frozen=True)
class Login:
    refresh_token: str
    scope: str
    account: str
    saved: str = ""


# ============================================================================= paths
def _cfg(cfg_dir: Optional[Union[str, Path]]) -> Path:
    from alex.store import config_dir
    return Path(cfg_dir) if cfg_dir is not None else config_dir()


def google_folder(cfg_dir: Optional[Union[str, Path]] = None) -> Path:
    return _cfg(cfg_dir) / GOOGLE_DIR


def client_path(cfg_dir: Optional[Union[str, Path]] = None) -> Path:
    return google_folder(cfg_dir) / CLIENT_FILE


def _check_athlete(athlete_id: Optional[str]) -> str:
    from alex.athletes import ID_RE
    if not ID_RE.match(str(athlete_id or "")):
        raise GoogleError("athlete", _m("google_cal.not_athlete_id", "'{id}' isn't an athlete id", id=athlete_id))
    return str(athlete_id)


def login_folder(cfg_dir: Optional[Union[str, Path]], athlete_id: str) -> Path:
    """``<config>/google/<athlete id>/``: derived from the id, never stored (like Garmin's, D-W242)."""
    return google_folder(cfg_dir) / _check_athlete(athlete_id)


def login_path(cfg_dir: Optional[Union[str, Path]], athlete_id: str) -> Path:
    return login_folder(cfg_dir, athlete_id) / LOGIN_FILE


def _store_user(athlete_id: str) -> str:
    return LOGIN_STORE_PREFIX + athlete_id


def _data_folders(cfg_dir: Optional[Union[str, Path]]) -> Tuple[str, ...]:
    from alex import athletes
    try:
        return tuple(a.data_folder for a in athletes.load(cfg_dir).athletes)
    except Exception:
        return ()


def _key(cfg_dir: Optional[Union[str, Path]], athlete_id: str) -> Tuple[str, str]:
    return (os.path.normcase(os.path.normpath(os.path.abspath(str(_cfg(cfg_dir))))), athlete_id)


def _seal(path: Path, kind: str, owner: str, store_user: str, payload: Dict[str, Any],
          cfg_dir: Optional[Union[str, Path]], what: str) -> None:
    if not SF.store_available():
        raise GoogleError("no_store", MSG_NO_STORE)
    try:
        SF.write_sealed(path, kind=kind, owner=owner, store_user=store_user, info=f"{kind}:{owner}", payload=payload,
                        data_folders=_data_folders(cfg_dir), what=what)
    except SF.FolderRefused as e:
        raise GoogleError("folder_refused", messages.text_of(e)) from None
    except SF.NoStore:
        raise GoogleError("no_store", MSG_NO_STORE) from None


def _open(path: Path, kind: str, owner: str, store_user: str) -> Optional[Dict[str, Any]]:
    """The payload, or None when the file is missing or doesn't open (fail closed)."""
    try:
        return SF.read_sealed(path, kind=kind, owner=owner, store_user=store_user, info=f"{kind}:{owner}")
    except SF.SecretError:
        return None


# ============================================================================= the OAuth client (one per PC)
def parse_client_file(raw: Union[bytes, str, Mapping[str, Any]]) -> OAuthClient:
    """The Desktop client JSON as Google Cloud gives it: an ``installed`` object with ``client_id``, ``client_secret``
    and ``token_uri``. Anything else: ``GoogleError("bad_client")``."""
    data: Any = raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = bytes(raw).decode("utf-8-sig")
        except UnicodeError:
            raise GoogleError("bad_client", MSG_BAD_CLIENT) from None
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError:
            raise GoogleError("bad_client", MSG_BAD_CLIENT) from None
    inst = data.get("installed") if isinstance(data, Mapping) else None
    if not isinstance(inst, Mapping):
        raise GoogleError("bad_client", MSG_BAD_CLIENT)
    vals = [inst.get(k) for k in ("client_id", "client_secret", "token_uri")]
    if not all(isinstance(v, str) and v.strip() and len(v) <= 2048 for v in vals):
        raise GoogleError("bad_client", MSG_BAD_CLIENT)
    return OAuthClient(vals[0].strip(), vals[1].strip())


def save_client(cfg_dir: Optional[Union[str, Path]], raw: Union[bytes, str, Mapping[str, Any]]) -> OAuthClient:
    """Check and keep the client file, encrypted (replaces any earlier one; the athletes' logins stay)."""
    c = parse_client_file(raw)
    _seal(client_path(cfg_dir), CLIENT_KIND, "client", CLIENT_STORE_USER,
          {"client_id": c.client_id, "client_secret": c.client_secret}, cfg_dir, "The Google client file")
    return c


def load_client(cfg_dir: Optional[Union[str, Path]] = None) -> Optional[OAuthClient]:
    p = _open(client_path(cfg_dir), CLIENT_KIND, "client", CLIENT_STORE_USER)
    if not p or not isinstance(p.get("client_id"), str) or not isinstance(p.get("client_secret"), str):
        return None
    return OAuthClient(p["client_id"], p["client_secret"])


def has_client(cfg_dir: Optional[Union[str, Path]] = None) -> bool:
    return load_client(cfg_dir) is not None


def remove_client(cfg_dir: Optional[Union[str, Path]] = None) -> List[str]:
    """Forget the client file and, with it, every athlete's Google login on this PC (files and password-store entries;
    nothing is sent to Google). Returns the athlete ids whose login was forgotten."""
    from alex.athletes import ID_RE
    folder = google_folder(cfg_dir)
    gone = []
    if folder.is_dir():
        for sub in folder.iterdir():
            if sub.is_dir() and ID_RE.match(sub.name):
                if (sub / LOGIN_FILE).exists():
                    gone.append(sub.name)
                forget_login(cfg_dir, sub.name)
    SF.remove_file(client_path(cfg_dir))
    SF.store_delete(CLIENT_STORE_USER)
    try:
        folder.rmdir()                   # only ever removes an empty folder
    except OSError:
        pass
    cfg_key = _key(cfg_dir, "")[0]
    for k in [k for k, f in _flows.items() if f["cfg_key"] == cfg_key]:
        del _flows[k]
    return gone


# ============================================================================= an athlete's login (sync.md#login)
def save_login(cfg_dir: Optional[Union[str, Path]], athlete_id: str, login: Login) -> None:
    aid = _check_athlete(athlete_id)
    _seal(login_path(cfg_dir, aid), LOGIN_KIND, aid, _store_user(aid),
          {"refresh_token": login.refresh_token, "scope": login.scope, "account": login.account,
           "saved": login.saved}, cfg_dir, "The Google login")


def read_login(cfg_dir: Optional[Union[str, Path]], athlete_id: Optional[str]) -> Optional[Login]:
    """This athlete's stored login, or None (none saved, or a file that doesn't open: another athlete's, a lost key)."""
    try:
        aid = _check_athlete(athlete_id)
    except GoogleError:
        return None
    p = _open(login_path(cfg_dir, aid), LOGIN_KIND, aid, _store_user(aid))
    if not p or not isinstance(p.get("refresh_token"), str) or not p["refresh_token"]:
        return None
    return Login(p["refresh_token"], str(p.get("scope") or ""), str(p.get("account") or ""), str(p.get("saved") or ""))


def forget_login(cfg_dir: Optional[Union[str, Path]], athlete_id: str) -> None:
    """Remove ``google_login.enc`` and its password-store entry, then the folder when that left it empty. The access
    token in memory goes too. Nothing is sent to Google (``disconnect`` revokes first)."""
    aid = _check_athlete(athlete_id)
    folder = login_folder(cfg_dir, aid)
    SF.remove_file(folder / LOGIN_FILE)
    try:
        folder.rmdir()
    except OSError:
        pass
    SF.store_delete(_store_user(aid))
    _access.pop(_key(cfg_dir, aid), None)


def status(cfg_dir: Optional[Union[str, Path]], athlete_id: Optional[str]) -> Dict[str, Any]:
    """What this PC knows, from local files only (never a Google call): the ``client``, ``connected``, ``account``
    and ``store_available`` fields of ``GET /api/google/status`` (sync.md#google-calendar)."""
    login = read_login(cfg_dir, athlete_id) if athlete_id else None
    return {"client": has_client(cfg_dir), "connected": login is not None,
            "account": login.account if login else None, "store_available": SF.store_available()}


# ============================================================================= transport
_transport: Any = None


def set_transport(t: Any) -> None:
    """Tests: the session every Google call uses when none is given (None: a real ``requests.Session``)."""
    global _transport
    _transport = t


def _session(session: Any = None) -> Any:
    if session is not None:
        return session
    if _transport is not None:
        return _transport
    import requests
    return requests.Session()


def _send(session: Any, method: str, url: str, **kw) -> Any:
    import requests
    try:
        return _session(session).request(method, url, timeout=TIMEOUT_S, **kw)
    except requests.exceptions.RequestException as e:
        lost = isinstance(e, (requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError)) or \
            re.search(r"aborted|reset|read timed out", str(e), re.I) is not None
        if lost and method != "GET":
            raise GoogleError("offline", MSG_NO_ANSWER, maybe_done=True) from None
        raise GoogleError("offline", MSG_OFFLINE) from None


def _json(resp: Any) -> Dict[str, Any]:
    try:
        data = resp.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _reason(data: Mapping[str, Any]) -> str:
    """The first ``errors[].reason`` of a Calendar API error, else its ``status`` or the OAuth ``error`` string."""
    err = data.get("error")
    if isinstance(err, Mapping):
        for e in err.get("errors") or ():
            if isinstance(e, Mapping) and e.get("reason"):
                return str(e["reason"])
        return str(err.get("status") or "")
    return str(err or "")


# ============================================================================= the login (sync.md#login)
#: state -> {verifier, athlete, cfg, cfg_key, redirect_uri, at}: logins waiting for Google's answer (memory only).
_flows: Dict[str, Dict[str, Any]] = {}
#: (config folder, athlete id) -> (access token, expiry as time.time()): memory only.
_access: Dict[Tuple[str, str], Tuple[str, float]] = {}


def reset() -> None:
    """Forget every waiting login and every access token (an athlete switch, tests; the stored logins stay). A login
    in progress is cancelled: Google's answer to it is then refused."""
    _flows.clear()
    _access.clear()


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def pkce_pair() -> Tuple[str, str]:
    """A PKCE verifier (64 characters of ``[A-Za-z0-9_-]``) and its S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{int(port)}{CALLBACK_PATH}"


def _prune(now: float) -> None:
    for k in [k for k, f in _flows.items() if now - f["at"] > FLOW_TTL_S]:
        del _flows[k]
    while len(_flows) >= FLOWS_MAX:
        del _flows[min(_flows, key=lambda k: _flows[k]["at"])]


def start_login(cfg_dir: Optional[Union[str, Path]], athlete_id: str, port: int, *, login_hint: str = "",
                clock: Callable[[], float] = time.time) -> str:
    """``POST /api/google/connect``: the Google consent URL for this athlete (the front end opens it in a new tab).
    Nothing is sent to Google here."""
    aid = _check_athlete(athlete_id)
    if not SF.store_available():
        raise GoogleError("no_store", MSG_NO_STORE)
    client = load_client(cfg_dir)
    if client is None:
        raise GoogleError("not_set_up", MSG_NOT_SET_UP)
    try:
        SF.check_folder(login_folder(cfg_dir, aid), _data_folders(cfg_dir), "The Google login")
    except SF.FolderRefused as e:
        raise GoogleError("folder_refused", messages.text_of(e)) from None
    now = clock()
    _prune(now)
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    ru = redirect_uri(port)
    _flows[state] = {"verifier": verifier, "athlete": aid, "cfg": cfg_dir, "cfg_key": _key(cfg_dir, aid)[0],
                     "redirect_uri": ru, "at": now}
    q = {"client_id": client.client_id, "redirect_uri": ru, "response_type": "code", "scope": " ".join(SCOPES),
         "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "access_type": "offline",
         "prompt": "consent"}
    if login_hint:
        q["login_hint"] = login_hint
    return AUTH_URI + "?" + urllib.parse.urlencode(q)


def _id_token_email(id_token: Any) -> str:
    """The ``email`` claim of the ``id_token`` (it came straight from Google's token endpoint over TLS, so its signature
    isn't checked here, as Google allows for that case)."""
    if not isinstance(id_token, str) or id_token.count(".") != 2:
        return ""
    part = id_token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode("utf-8"))
    except (ValueError, UnicodeError):
        return ""
    v = claims.get("email") if isinstance(claims, dict) else None
    return v if isinstance(v, str) else ""


def finish_login(params: Mapping[str, Any], *, session: Any = None, clock: Callable[[], float] = time.time,
                 now_text: str = "") -> Dict[str, Any]:
    """The callback's work: check ``state`` (one use, 10 minutes), exchange the code with the PKCE verifier, check the
    scope, read the email and store the login for the athlete the login was started for. Returns ``{ok: True,
    athlete_id, account, message}``; raises ``GoogleError`` (``state``, ``denied``, ``token``, ``scope``,
    ``not_set_up``, ``offline``, ``no_store``, ``folder_refused``)."""
    state = str(params.get("state") or "")
    flow = _flows.pop(state, None) if state else None
    if flow is None or clock() - flow["at"] > FLOW_TTL_S:
        raise GoogleError("state", MSG_STATE)
    if params.get("error"):
        raise GoogleError("denied", MSG_DENIED, reason=str(params.get("error"))[:100])
    code = str(params.get("code") or "")
    if not code:
        raise GoogleError("denied", MSG_DENIED)
    cfg, aid = flow["cfg"], flow["athlete"]
    client = load_client(cfg)
    if client is None:
        raise GoogleError("not_set_up", MSG_NOT_SET_UP)
    resp = _send(session, "POST", TOKEN_URI, data={
        "code": code, "client_id": client.client_id, "client_secret": client.client_secret,
        "redirect_uri": flow["redirect_uri"], "grant_type": "authorization_code", "code_verifier": flow["verifier"]})
    tok = _json(resp)
    if resp.status_code != 200 or not tok.get("access_token"):
        raise GoogleError("token", _m("google_cal.token_refused",
                                      "Google refused the sign-in: press Connect to Google again."),
                          resp.status_code, _reason(tok))
    scope = str(tok.get("scope") or "")
    if SCOPE_CALENDAR not in scope.split():
        raise GoogleError("scope", MSG_SCOPE)
    refresh = tok.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise GoogleError("token", _m("google_cal.no_refresh_token",
                                      "Google sent no lasting sign-in: press Connect to Google again."))
    account = _id_token_email(tok.get("id_token"))
    save_login(cfg, aid, Login(refresh, scope, account, now_text))
    _access[_key(cfg, aid)] = (str(tok["access_token"]), clock() + float(tok.get("expires_in") or 3600))
    msg = (_m("google_cal.connected_as", "Connected to Google as {account}.", account=account) if account
           else _m("google_cal.connected", "Connected to Google."))
    return {"ok": True, "athlete_id": aid, "account": account, "message": msg}


_PAGE = {
    "en": {"ok": "Connected to Google", "fail": "Not connected to Google", "close": "You can close this tab.",
           "lang": "en"},
    "fr": {"ok": "Connecté à Google", "fail": "Pas connecté à Google", "close": "Vous pouvez fermer cet onglet.",
           "lang": "fr"},
}
_PAGE_MSG_FR = {
    "ok": "Connecté à Google en tant que {account}.", "ok_plain": "Connecté à Google.",
    "state": "Cette connexion est trop ancienne ou a déjà servi : cliquez à nouveau sur Se connecter à Google.",
    "denied": "La connexion a été annulée chez Google : rien n'a été connecté.",
    "scope": "Autorisez ALEX Planner à créer ses propres agendas, puis réessayez.",
    "token": "Google a refusé la connexion : cliquez à nouveau sur Se connecter à Google.",
    "not_set_up": "Google n'est pas configuré sur ce PC : choisissez d'abord le fichier du client Desktop app.",
    "offline": "Impossible de joindre Google. Rien n'a été modifié.",
    "no_store": "Ce PC n'a pas de gestionnaire de mots de passe : la connexion Google ne peut pas être gardée en "
                "sécurité.",
    "folder_refused": "La connexion Google ne peut pas être gardée dans ce dossier : rien n'a été enregistré.",
}


@dataclass(frozen=True)
class CallbackResult:
    ok: bool
    status_code: int
    html: str
    athlete_id: Optional[str] = None
    account: str = ""
    kind: str = ""
    message: str = ""


def handle_callback(params: Mapping[str, Any], *, lang: str = "en", session: Any = None,
                    clock: Callable[[], float] = time.time, now_text: str = "") -> CallbackResult:
    """``GET /api/google/callback``: ``finish_login`` and the tiny page Google's tab lands on ("Connected to Google.
    You can close this tab.", en / fr). Never raises for a Google answer: a refusal is a 400 page."""
    words = _PAGE.get(lang) or _PAGE["en"]
    try:
        r = finish_login(params, session=session, clock=clock, now_text=now_text)
        ok, code, aid, account, kind, msg = True, 200, r["athlete_id"], r["account"], "", r["message"]
        if words["lang"] == "fr":
            shown = (_PAGE_MSG_FR["ok"].format(account=account) if account else _PAGE_MSG_FR["ok_plain"])
        else:
            shown = msg
    except GoogleError as e:
        ok, code, aid, account, kind, msg = False, 400, None, "", e.kind, e.message
        shown = _PAGE_MSG_FR.get(e.kind, e.message) if words["lang"] == "fr" else e.message
    title = words["ok"] if ok else words["fail"]
    page = ("<!doctype html><html lang=\"{l}\"><head><meta charset=\"utf-8\"><title>{t}</title>"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<style>body{{font:16px system-ui,sans-serif;margin:3em auto;max-width:36em;padding:0 1em;"
            "background:#fff;color:#1a1a1a}}@media (prefers-color-scheme:dark){{body{{background:#161616;"
            "color:#eee}}}}</style></head><body><h1>{t}</h1><p>{m}</p><p>{c}</p></body></html>").format(
        l=words["lang"], t=html.escape(title), m=html.escape(shown), c=html.escape(words["close"]))
    return CallbackResult(ok, code, page, aid, account, kind, msg)


def disconnect(cfg_dir: Optional[Union[str, Path]], athlete_id: str, *, session: Any = None) -> Dict[str, Any]:
    """*Disconnect* (sync.md#life-of-the-calendar): revoke the refresh token at Google, then forget the login on this PC
    (always, even when Google can't be reached: ``revoked`` is then False). The calendar and its events stay on
    Google."""
    aid = _check_athlete(athlete_id)
    login = read_login(cfg_dir, aid)
    revoked = False
    message = _m("google_cal.disconnected", "Disconnected from Google.")
    if login is not None:
        try:
            resp = _send(session, "POST", REVOKE_URI, data={"token": login.refresh_token})
            revoked = resp.status_code in (200, 400)       # 400: the token was already invalid
        except GoogleError:
            message = _m("google_cal.disconnected_offline",
                         "Disconnected on this PC, but Google couldn't be reached to cancel the login: remove "
                         "ALEX Planner in your Google account's security settings if you want it cancelled there too.")
    forget_login(cfg_dir, aid)
    return {"ok": True, "revoked": revoked, "message": message}


# ============================================================================= the REST calls
def _q(s: str) -> str:
    return urllib.parse.quote(str(s), safe="")


class Client:
    """The Calendar API for one athlete's stored login. ``session``: a ``requests.Session`` (default) or the tests'
    ``FakeGoogle``; ``clock`` / ``sleep`` for the token expiry and the one rate-limit wait."""

    def __init__(self, cfg_dir: Optional[Union[str, Path]], athlete_id: str, *, session: Any = None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        self.cfg_dir = cfg_dir
        self.athlete_id = _check_athlete(athlete_id)
        self.session = _session(session)
        self.clock = clock
        self.sleep = sleep
        self._k = _key(cfg_dir, self.athlete_id)

    # ------------------------------------------------------------------ tokens
    def login(self) -> Login:
        login = read_login(self.cfg_dir, self.athlete_id)
        if login is None:
            raise GoogleError("not_connected", MSG_NOT_CONNECTED)
        return login

    @property
    def account(self) -> str:
        return self.login().account

    def _lost(self) -> GoogleError:
        """Google refused this login: revoke it at Google (best effort, as *Disconnect*: a token still valid there, e.g.
        after one 403 ``insufficientPermissions``, must not outlive its file), then forget it on this PC."""
        login = read_login(self.cfg_dir, self.athlete_id)
        if login is not None:
            try:
                _send(self.session, "POST", REVOKE_URI, data={"token": login.refresh_token})
            except GoogleError:
                pass                                       # offline: forgotten here all the same
        forget_login(self.cfg_dir, self.athlete_id)
        return GoogleError("reconnect", MSG_RECONNECT)

    def access_token(self, force: bool = False) -> str:
        login = self.login()                 # every call: a login forgotten or no longer opening stops at once
        cached = _access.get(self._k)
        if cached and not force and cached[1] - TOKEN_MARGIN_S > self.clock():
            return cached[0]
        client = load_client(self.cfg_dir)
        if client is None:
            raise GoogleError("not_set_up", MSG_NOT_SET_UP)
        resp = _send(self.session, "POST", TOKEN_URI, data={
            "client_id": client.client_id, "client_secret": client.client_secret,
            "refresh_token": login.refresh_token, "grant_type": "refresh_token"})
        data = _json(resp)
        if resp.status_code != 200 or not data.get("access_token"):
            _access.pop(self._k, None)
            if data.get("error") in ("invalid_grant", "unauthorized_client", "invalid_client") \
                    or resp.status_code == 401:
                raise self._lost()                        # never retried: the user connects again
            raise GoogleError("http", _m("google_cal.refresh_http", "Google answered {status} to the token refresh.",
                                         status=resp.status_code), resp.status_code, _reason(data))
        tok = str(data["access_token"])
        _access[self._k] = (tok, self.clock() + float(data.get("expires_in") or 3600))
        return tok

    # ------------------------------------------------------------------ one call
    def request(self, method: str, path: str, *, params: Optional[Mapping[str, Any]] = None,
                body: Optional[Mapping[str, Any]] = None, headers: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
        """One Calendar API call (``path`` under ``/calendar/v3``) → its JSON (``{}`` for an empty answer). A 401 gets
        one fresh access token; a rate limit one 2 s wait; then ``GoogleError``."""
        url = API + path
        fresh = rate_wait = False
        while True:
            h = {"Authorization": "Bearer " + self.access_token(force=fresh)}
            h.update(headers or {})
            kw: Dict[str, Any] = {"headers": h}
            if params:
                kw["params"] = dict(params)
            if body is not None:
                kw["json"] = dict(body)
            resp = _send(self.session, method, url, **kw)
            sc = resp.status_code
            if sc < 400:
                return _json(resp) if sc != 204 else {}
            data = _json(resp)
            reason = _reason(data)
            if sc == 401:
                _access.pop(self._k, None)
                if not fresh:
                    fresh = True
                    continue
                raise self._lost()
            if sc == 429 or (sc == 403 and reason in RATE_REASONS):
                if not rate_wait:
                    rate_wait = True
                    self.sleep(RATE_WAIT_S)
                    continue
                raise GoogleError("rate_limited", MSG_RATE, sc, reason)
            if sc == 403 and reason == "insufficientPermissions":
                raise self._lost()
            msg = ""
            err = data.get("error")
            if isinstance(err, Mapping) and err.get("message"):
                msg = str(err["message"])[:200]
            text = (_m("google_cal.http_reason", "Google answered {status}: {reason}.", status=sc, reason=msg) if msg
                    else _m("google_cal.http", "Google answered {status}.", status=sc))
            raise GoogleError("http", text, sc, reason)

    # ------------------------------------------------------------------ calendars
    def calendar_get(self, calendar_id: str) -> Dict[str, Any]:
        return self.request("GET", f"/calendars/{_q(calendar_id)}")

    def calendar_insert(self, summary: str, description: str = "", time_zone: str = "") -> Dict[str, Any]:
        body: Dict[str, Any] = {"summary": summary}
        if description:
            body["description"] = description
        if time_zone:
            body["timeZone"] = time_zone
        return self.request("POST", "/calendars", body=body)

    def calendar_patch(self, calendar_id: str, **fields: Any) -> Dict[str, Any]:
        """``calendars.patch``: the ``calendar.app.created`` scope allows it (Google's reference, checked Dec 3, 2026)."""
        return self.request("PATCH", f"/calendars/{_q(calendar_id)}", body=fields)

    def calendar_delete(self, calendar_id: str) -> None:
        self.request("DELETE", f"/calendars/{_q(calendar_id)}")

    # ------------------------------------------------------------------ events
    def events_list(self, calendar_id: str, time_min: Optional[str] = None, *, time_max: Optional[str] = None,
                    private: Optional[str] = None, max_results: int = 2500,
                    max_pages: Optional[int] = None, single_events: bool = True) -> List[Dict[str, Any]]:
        """Every event ending after ``time_min`` and starting before ``time_max`` (RFC 3339; None: no bound), single
        events (``single_events`` False: a recurring event once), deleted ones left out; ``private`` (``key=value``)
        keeps the events with that private extended property only; paged (at most ``max_pages`` pages when given)."""
        out: List[Dict[str, Any]] = []
        params: Dict[str, Any] = {"singleEvents": "true" if single_events else "false", "showDeleted": "false",
                                  "maxResults": int(max_results)}
        if time_min:
            params["timeMin"] = time_min
        if time_max:
            params["timeMax"] = time_max
        if private:
            params["privateExtendedProperty"] = private
        pages = 0
        while True:
            data = self.request("GET", f"/calendars/{_q(calendar_id)}/events", params=params)
            out.extend(i for i in data.get("items") or () if isinstance(i, dict))
            pages += 1
            nxt = data.get("nextPageToken")
            if not nxt or (max_pages is not None and pages >= max_pages):
                return out
            params = dict(params, pageToken=nxt)

    def event_get(self, calendar_id: str, event_id: str) -> Dict[str, Any]:
        """``events.get``: one event, a deleted one too (``status: cancelled``)."""
        return self.request("GET", f"/calendars/{_q(calendar_id)}/events/{_q(event_id)}")

    def event_insert(self, calendar_id: str, body: Mapping[str, Any]) -> Dict[str, Any]:
        return self.request("POST", f"/calendars/{_q(calendar_id)}/events", body=body)

    def event_update(self, calendar_id: str, event_id: str, body: Mapping[str, Any],
                     etag: Optional[str] = None) -> Dict[str, Any]:
        """``events.update`` (a full replace); with ``etag`` an ``If-Match`` (412 when the event changed since)."""
        return self.request("PUT", f"/calendars/{_q(calendar_id)}/events/{_q(event_id)}", body=body,
                            headers={"If-Match": etag} if etag else None)

    def event_delete(self, calendar_id: str, event_id: str) -> None:
        self.request("DELETE", f"/calendars/{_q(calendar_id)}/events/{_q(event_id)}")
