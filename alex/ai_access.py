"""QoL-22: Settings → AI access, per PC (docs/architecture.md#ai-access, D-W279).

*AI access* is ``off`` / ``read`` / ``write`` (Off / Read only / Read and write), kept in the per-user ``config.json``
next to the athletes (``ai_access``; omitted = ``write``, Q7): it belongs to this PC, not to the plan. It applies to the
requests that carry ``X-Alex-Client`` (the MCP server sends ``mcp; <client name>``):

- ``off``: every API call answers 403 except ``GET /api/setup`` (which only identifies the app);
- ``read``: reads only; a batch preview or apply and an undo answer 403;
- ``write``: reads, batch previews and applies, and undoing the AI's own last change.

Whatever the mode, such a client writes only through ``/api/batch/apply`` and ``/api/undo`` (D-W271): any other write
answers 403; and it never reads the raw activity routes, planned vs done, the whole workspace or the Garmin routes but
the status (``raw_refusal``, Fix pack 2 m7). One POST reads new activities from Garmin (``SYNC_PATH``, D-W373): allowed in
``read`` and ``write``, since it never changes the plan's sessions, only the activity cache and the links to it.
One more thing an AI may ask
for is a push to Garmin (``PUSH_PATHS``, D-W380): mode ``write`` and its own setting ``ai_push`` (off by default, D-W382), checked
by the route. The header is the AI's own label, not a password: the local API answers only on 127.0.0.1 (D-W75) and
this is a guard against mistakes. The activity detail level (``settings.ai_activity_level``) belongs to the athlete's
workspace, not here.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional, Union

from alex.store import check_config, config_dir, read_config, write_config

KEY = "ai_access"
MODES = ("off", "read", "write")
DEFAULT = "write"
HEADER = "X-Alex-Client"
CLIENT_PREFIX = "mcp"
#: The POST paths an AI client may call as reads (they write nothing).
READ_POSTS = ("/api/batch/preview", "/api/preview/workout", "/api/preview/set", "/api/preview/quick-add",
              "/api/exchange/import")
#: The only writes an AI client may call (mode write).
WRITE_PATHS = ("/api/batch/apply", "/api/undo")
#: Reads new activities from Garmin into the app and answers with counts only (D-W373). Never a push.
SYNC_PATH = "/api/activities/ai/read"
#: Claude's push to Garmin (docs/architecture.md#push): the check and the run of exactly that check. Mode write, and
#: ``ai_push`` on.
PUSH_KEY = "ai_push"
PUSH_PATHS = ("/api/ai-push/preview", "/api/ai-push/run")


def _cfg(cfg_dir: Optional[Union[str, Path]]) -> Path:
    return Path(cfg_dir) if cfg_dir is not None else config_dir()


def get_mode(cfg_dir: Optional[Union[str, Path]] = None) -> str:
    v = read_config(_cfg(cfg_dir)).get(KEY)
    return v if v in MODES else DEFAULT


def set_mode(mode: str, cfg_dir: Optional[Union[str, Path]] = None) -> str:
    """Write the mode into ``config.json`` (the other keys kept). ``ValueError`` for an unknown mode."""
    if mode not in MODES:
        raise ValueError(f"AI access is one of {', '.join(MODES)}")
    cfg = _cfg(cfg_dir)
    check_config(cfg)
    data = read_config(cfg)
    if mode == DEFAULT:
        data.pop(KEY, None)
    else:
        data[KEY] = mode
    write_config(cfg, data)
    return mode


def get_push(cfg_dir: Optional[Union[str, Path]] = None) -> bool:
    """Settings → AI access → "Claude can push to Garmin" (D-W382): off unless it is exactly ``true``."""
    return read_config(_cfg(cfg_dir)).get(PUSH_KEY) is True


def set_push(on: bool, cfg_dir: Optional[Union[str, Path]] = None) -> bool:
    cfg = _cfg(cfg_dir)
    check_config(cfg)
    data = read_config(cfg)
    if on:
        data[PUSH_KEY] = True
    else:
        data.pop(PUSH_KEY, None)
    write_config(cfg, data)
    return bool(on)


def client_of(headers: Mapping[str, Any]) -> Optional[str]:
    """The ``X-Alex-Client`` value when it names an AI client (``mcp; Claude Desktop``), else None."""
    v = headers.get(HEADER) or headers.get(HEADER.lower())
    if not v or not str(v).strip().lower().startswith(CLIENT_PREFIX):
        return None
    return str(v).strip()[:120]


def raw_refusal(path: str) -> Optional[str]:
    """Fix pack 2 (m7): the raw data an AI client never reads, in any mode (defence in depth: the MCP server's allow list
    doesn't reach them either). Activities only through the stripped ``GET /api/activities/ai`` (titles, Garmin ids and
    start times stay in the app); planned vs done through it too; never the whole workspace; no Garmin route but the
    ``status`` count; no Google calendar route at all (QoL-21, D-W330)."""
    p = path.rstrip("/") or path
    if p in ("/api/activities/ai", SYNC_PATH):
        return None
    if p == "/api/activities" or p.startswith("/api/activities/") or p == "/api/planned-vs-done" or (
            p.startswith("/api/calendar/") and p.endswith("/planned-vs-done")):
        return ("an AI client reads activities only through GET /api/activities/ai, at the privacy level the user set "
                "(get_planned_vs_done, get_activities, get_activity)")
    if p == "/api/fitness" or p.startswith("/api/fitness/"):       # tools T4 (D-W351): names and dates stay in the app
        return ("an AI client reads the max HR log and the race-time predictor only through GET /api/activities/ai "
                "(view=fitness, get_fitness_estimates); it can't apply a max HR, add a race or mark a reading: the user does "
                "it in Profile")
    if p == "/api/workspace" or p.startswith("/api/workspace/"):
        return "an AI client reads the plan through its own routes (the MCP tools), never the whole workspace"
    if (p == "/api/garmin" or p.startswith("/api/garmin/")) and p != "/api/garmin/status":
        return ("an AI client doesn't use the Garmin routes (only the count of GET /api/garmin/status): the user does it in "
                "the app")
    if p == "/api/google" or p.startswith("/api/google/"):       # QoL-21 (D-W330): not even the status
        return "an AI client can't update the Google calendar: the user does it in the app (Sync)"
    return None


def refusal(mode: str, method: str, path: str) -> Optional[str]:
    """Why an AI client's request is refused (403), or None when it may go through."""
    if path == "/api/setup" and method in ("GET", "HEAD"):
        return None
    if not path.startswith("/api/"):
        return None
    if mode == "off":
        return "AI access is off in Settings (AI access): the user can turn it on in the app"
    raw = raw_refusal(path)
    if raw is not None:
        return raw
    if method in ("GET", "HEAD", "OPTIONS"):
        return None
    if path == SYNC_PATH:
        return None
    if path in READ_POSTS and path != "/api/batch/preview":
        return None
    if path == "/api/batch/preview" or path in WRITE_PATHS or path in PUSH_PATHS:
        if mode != "write":
            return "AI access is set to read only in Settings: the user can allow changes there (Read and write)"
        return None
    return ("an AI client changes the plan only through a previewed batch (POST /api/batch/preview, then apply); the "
            "profile, sports and settings are changed in the app")
