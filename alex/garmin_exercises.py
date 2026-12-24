"""Garmin's exercise list (WP17 M2a, docs/sports/strength.md#garmins-exercise-list; docs/garmin-format.md#strength):
read from the two files Garmin's website serves to anyone, kept in one cache file per installation beside the
athletes' folders, searched and matched here.

The files are read over HTTPS with no login and no cookies, never following a redirect to another host, and only when
asked (``read``): when strength is first used, again once the copy is older than 30 days, or on the athlete's button.
A read that fails keeps the copy there was. The list stays Garmin's: the workspace and a share file hold only the keys
of the exercises in use, never this list.

The list file as read on Dec 21, 2026 (the probe): ``[{"exerciseCategoryKey": "SQUAT", "exercisesInCategory":
[{"exerciseKey", "primaryMuscles", "secondaryMuscles", "equipmentKeys"}]}]``. ``parse_list`` takes that shape only and
refuses a file it finds no exercise in.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, Union

from alex.messages import msg as _m
from alex.sports.strength_match import normalise, suggest, variants

HOST = "connect.garmin.com"
BASE = "https://" + HOST
LIST_PATH = "/web-data/exercises/exerciseToEquipments.json"
NAMES_PATHS = {"en": "/web-translations/exercise_types/exercise_types.properties",
               "fr": "/web-translations/exercise_types/exercise_types_fr.properties"}
CACHE_FILE = "garmin_exercises.json"
CACHE_VERSION = 1
MAX_BYTES = 4_000_000                    # the list is about 400 KB
TIMEOUT_SEC = 20
MAX_AGE_DAYS = 30
USER_AGENT = "exercise-list-reader/1.0"  # names nobody
NO_FETCH_ENV = "ALEX_PLANNER_NO_EXERCISE_FETCH"      # set by the tests: no real request, ever
SKIPPED = ("MOVE", "POSE")               # the yoga, Pilates and mobility moves and poses
SEARCH_LIMIT = 30
NAME_MAX = 200
_KEY = re.compile(r"[A-Z0-9][A-Z0-9_]*")


class CatalogueError(Exception):
    """The list could not be read. ``message`` is coded (``alex.messages``)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Fetched:
    body: bytes
    last_modified: Optional[str] = None


Fetch = Callable[[str], Fetched]


class _SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or u.hostname != HOST:
            raise urllib.error.HTTPError(req.full_url, code, "redirect to another address refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_fetch(url: str) -> Fetched:
    """One GET of a public file of Garmin's website: no login, no cookies, a size limit and a time limit."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or u.hostname != HOST:
        raise CatalogueError(_m("exercise_list.offline", "Garmin's exercise list can't be read ({detail})",
                                detail="address refused"))
    if os.environ.get(NO_FETCH_ENV):
        raise CatalogueError(_m("exercise_list.offline", "Garmin's exercise list can't be read ({detail})",
                                detail="reading is switched off"))
    opener = urllib.request.build_opener(_SameHost())
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with opener.open(request, timeout=TIMEOUT_SEC) as response:
            body = response.read(MAX_BYTES + 1)
            modified = response.headers.get("Last-Modified")
    except urllib.error.HTTPError as e:
        raise CatalogueError(_m("exercise_list.offline", "Garmin's exercise list can't be read ({detail})",
                                detail=f"HTTP {e.code}")) from None
    except (OSError, ValueError) as e:
        raise CatalogueError(_m("exercise_list.offline", "Garmin's exercise list can't be read ({detail})",
                                detail=str(getattr(e, "reason", e))[:120])) from None
    if len(body) > MAX_BYTES:
        raise CatalogueError(_m("exercise_list.too_big", "Garmin's exercise list is larger than expected, so it "
                                "wasn't read"))
    return Fetched(body, modified)


def _changed() -> CatalogueError:
    return CatalogueError(_m("exercise_list.changed", "Garmin's exercise list isn't in a form this version of the app "
                             "knows"))


# ----------------------------------------------------------------------------- reading the files
def _text(value: str) -> str:
    """``value`` as it can be saved: a pair of surrogates is the one character it stands for, half of one is "?"; a name
    longer than any real one is cut."""
    return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace").strip()[:NAME_MAX]


def _strings(node: Dict[str, Any], key: str) -> List[str]:
    return [_text(x) for x in node.get(key) or [] if isinstance(x, str) and x.strip()]


def parse_list(body: bytes) -> Dict[str, Dict[str, Dict[str, List[str]]]]:
    """``{category: {exercise key: {equipment, primary, secondary}}}`` from the list file. A key that isn't plain
    capitals, digits and ``_`` is left out (one of Garmin's ends with a space): Garmin stores a key it doesn't know as
    no exercise, without an error."""
    out: Dict[str, Dict[str, Dict[str, List[str]]]] = {}
    try:
        for cat in json.loads(body.decode("utf-8-sig")):
            category = cat["exerciseCategoryKey"]
            if category in SKIPPED or not _KEY.fullmatch(category):
                continue
            for node in cat["exercisesInCategory"]:
                if _KEY.fullmatch(node["exerciseKey"]):
                    out.setdefault(category, {})[node["exerciseKey"]] = {
                        "equipment": _strings(node, "equipmentKeys"),
                        "primary": _strings(node, "primaryMuscles"), "secondary": _strings(node, "secondaryMuscles")}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise _changed() from None
    if not out:
        raise _changed()
    return out


def _unescape(text: str) -> str:
    def one(m: "re.Match[str]") -> str:
        s = m.group(1)
        if s.startswith("u"):
            return chr(int(s[1:], 16))
        return {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}.get(s, s)
    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)", one, text)


def parse_properties(body: bytes) -> Dict[str, str]:
    """A Java ``.properties`` file of names."""
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = body.decode("latin-1")
    out: Dict[str, str] = {}
    held: List[str] = []                                      # the lines before this one that go on
    for raw in text.splitlines():
        part = raw.lstrip()
        if not held and (not part or part[0] in "#!"):
            continue
        if (len(part) - len(part.rstrip("\\"))) % 2:          # continued on the next line
            held.append(part[:-1])
            continue
        line = "".join(held + [part])
        held = []
        m = re.match(r"((?:\\.|[^\\=:\s])+)\s*[=:]?\s*(.*)$", line)
        if m:
            out[_text(_unescape(m.group(1)))] = _text(_unescape(m.group(2)))
    return out


def _words_of(key: str) -> str:
    return key.replace("_", " ").strip().capitalize()


def build(listing: Dict[str, Dict[str, Dict[str, List[str]]]], names: Dict[str, Dict[str, str]]
          ) -> List[Dict[str, Any]]:
    """The cached form: categories by key, each with its exercises and their names per language."""
    def named(*keys: str) -> Dict[str, str]:
        out = {}
        for lang, props in names.items():
            found = next((props[k] for k in keys if props.get(k)), None)
            if found:
                out[lang] = found
        return out
    return [{"key": category, "names": named(f"category_type_{category}"),
             "exercises": [{"key": key, "names": named(f"{category}_{key}", f"exercise_type_{key}"), **info}
                           for key, info in sorted(listing[category].items())]}
            for category in sorted(listing)]


# ----------------------------------------------------------------------------- the cache
def cache_path(cfg_dir: Union[str, Path]) -> Path:
    return Path(cfg_dir) / CACHE_FILE


def _sound(data: Any) -> bool:
    """Whether a copy has the form ``read`` gives it (a damaged one counts as none: it is read again)."""
    def node(x: Any) -> bool:
        return (isinstance(x, dict) and isinstance(x.get("key"), str) and isinstance(x.get("names"), dict)
                and all(isinstance(v, str) for v in x["names"].values()))

    def words(x: Any) -> bool:
        return isinstance(x, list) and all(isinstance(v, str) for v in x)
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return False
    categories = data.get("categories")
    return (words(data.get("languages")) and isinstance(data.get("last_modified"), (str, type(None)))
            and isinstance(data.get("read_at"), str) and isinstance(categories, list) and bool(categories)
            and all(node(c) and isinstance(c.get("exercises"), list) and all(
                node(x) and all(words(x.get(k)) for k in ("equipment", "primary", "secondary"))
                for x in c["exercises"]) for c in categories))


_loaded: Dict[str, Tuple[Tuple[int, int], Dict[str, Any]]] = {}


def load(cfg_dir: Union[str, Path]) -> Optional[Dict[str, Any]]:
    """The copy of the list, None without a readable one."""
    path = cache_path(cfg_dir)
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        hit = _loaded.get(str(path))
        if hit and hit[0] == stamp:
            return hit[1]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not _sound(data):
        return None
    _loaded[str(path)] = (stamp, data)
    return data


def state(cfg_dir: Union[str, Path], now: dt.datetime) -> Dict[str, Any]:
    """What the screens say of the copy: when it was read, how big it is, and whether it is due to be read again."""
    data = load(cfg_dir)
    if data is None:
        return {"read": False, "read_at": None, "last_modified": None, "age_days": None, "due": True,
                "categories": 0, "exercises": 0, "languages": []}
    try:
        age = (now.date() - dt.datetime.fromisoformat(data["read_at"]).date()).days
    except (KeyError, TypeError, ValueError):
        age = MAX_AGE_DAYS + 1
    return {"read": True, "read_at": data.get("read_at"), "last_modified": data.get("last_modified"),
            "age_days": age, "due": age > MAX_AGE_DAYS or age < 0, "categories": len(data["categories"]),
            "exercises": sum(len(c["exercises"]) for c in data["categories"]),
            "languages": list(data.get("languages") or [])}


def read(cfg_dir: Union[str, Path], now: dt.datetime, fetch: Optional[Fetch] = None) -> Dict[str, Any]:
    """Read the list and the names (English and French) and replace the copy; ``CatalogueError`` leaves it as it was."""
    from alex.store import atomic_write
    fetch = fetch or http_fetch
    listed = fetch(BASE + LIST_PATH)
    listing = parse_list(listed.body)
    names = {}
    for lang, path in NAMES_PATHS.items():
        props = parse_properties(fetch(BASE + path).body)
        if not any(k.startswith(("category_type_", "exercise_type_")) for k in props):
            raise _changed()
        names[lang] = props
    data = {"version": CACHE_VERSION, "read_at": now.replace(microsecond=0, tzinfo=None).isoformat(),
            "last_modified": listed.last_modified, "languages": sorted(names), "categories": build(listing, names)}
    try:
        atomic_write(cache_path(cfg_dir), json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except OSError as e:
        raise CatalogueError(_m("exercise_list.not_saved", "Garmin's exercise list was read but couldn't be saved "
                                "({detail})", detail=e.strerror or str(e))) from None
    return state(cfg_dir, now)


# ----------------------------------------------------------------------------- search and suggestions
def entries(data: Optional[Dict[str, Any]], lang: str = "en") -> List[Dict[str, Any]]:
    """Every exercise of the copy, and the general entry of each category: the one whose key is the category's, else
    the category itself (``key`` None)."""
    out: List[Dict[str, Any]] = []
    for cat in (data or {}).get("categories") or []:
        key = cat["key"]
        category_en = cat["names"].get("en") or _words_of(key)
        category_name = cat["names"].get(lang) or category_en

        def entry(ex_key: Optional[str], names: Dict[str, str], ex: Dict[str, Any], general: bool) -> Dict[str, Any]:
            name_en = names.get("en") or _words_of(ex_key or key)
            return {"category": key, "key": ex_key, "name": names.get(lang) or name_en, "name_en": name_en,
                    "category_name": category_name, "equipment": ex.get("equipment") or [],
                    "muscles": {"primary": ex.get("primary") or [], "secondary": ex.get("secondary") or []},
                    "general": general}
        if not any(x["key"] == key for x in cat["exercises"]):
            out.append(entry(None, cat["names"], {}, True))
        out += [entry(x["key"], x["names"], x, x["key"] == key) for x in cat["exercises"]]
    return out


def find(data: Optional[Dict[str, Any]], category: str, key: Optional[str], lang: str = "en"
         ) -> Optional[Dict[str, Any]]:
    """The entry of a Garmin pair, None when the copy doesn't have it."""
    return next((e for e in entries(data, lang) if e["category"] == category
                 and (e["key"] == key or (key is None and e["general"]))), None)


def names_of(data: Optional[Dict[str, Any]], pairs: Iterable[Tuple[str, Optional[str]]], lang: str = "en"
             ) -> List[Dict[str, Any]]:
    """``{category, key, name}`` per Garmin pair: the name of the copy, else the key as words."""
    held = {(e["category"], e["key"]): e["name"] for e in entries(data, lang)}
    held.update({(e["category"], None): e["name"] for e in entries(data, lang) if e["general"]})
    return [{"category": c, "key": k, "name": held.get((c, k)) or _words_of(k or c)} for c, k in dict.fromkeys(pairs)]


def checker(data: Optional[Dict[str, Any]]) -> Optional[Callable[[str, Optional[str]], bool]]:
    """Whether Garmin knows a pair (key None = the category's general entry), as a push asks before it sends one; None
    without a copy of the list. A category the copy leaves out on purpose can't be told, so it passes."""
    if data is None:
        return None
    pairs = {(c["key"], x["key"]) for c in data["categories"] for x in c["exercises"]}
    categories = {c["key"] for c in data["categories"]}
    return lambda category, key: category in SKIPPED or (category in categories if key is None
                                                         else (category, key) in pairs)


def search(data: Optional[Dict[str, Any]], q: str = "", *, category: Optional[str] = None,
           muscle: Optional[str] = None, equipment: Optional[str] = None, lang: str = "en",
           limit: int = SEARCH_LIMIT) -> List[Dict[str, Any]]:
    """The exercises whose name, category, muscles or equipment hold every word of ``q``, the closest names first."""
    wanted = [v.split() for v in variants(q or "")]
    scored = []
    for n, e in enumerate(entries(data, lang)):
        muscles = e["muscles"]["primary"] + e["muscles"]["secondary"]
        if category and e["category"] != category:
            continue
        if muscle and muscle.upper() not in (m.upper() for m in muscles):
            continue
        if equipment and equipment.upper() not in (x.upper() for x in e["equipment"]) \
                and not (equipment.lower() == "none" and not e["equipment"]):
            continue
        names = [normalise(e["name"]), normalise(e["name_en"])]
        hay = normalise(" ".join(names + [e["category_name"], e["category"]] + muscles + e["equipment"])).split()
        hit = next((words for words in wanted if all(any(h.startswith(w) for h in hay) for w in words)), None)
        if hit is None:
            continue
        text = " ".join(hit)
        in_name = all(any(h.startswith(w) for name in names for h in name.split()) for w in hit)
        rank = (0 if text in names else 1 if any(x.startswith(text) for x in names) else 2 if in_name else 3)
        scored.append((rank, 0 if e["general"] else 1, len(e["name"]), n, e))
    scored.sort(key=lambda x: x[:4])
    return [x[4] for x in scored[:max(0, limit)]]


def suggestions(data: Optional[Dict[str, Any]], name: str, lang: str = "en"
                ) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(exact, nearest five)`` for a typed name (``strength_match.suggest``)."""
    return suggest(name, entries(data, lang))
