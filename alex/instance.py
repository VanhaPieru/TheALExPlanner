"""Finding a running ALEX Planner on this PC (``app.py``'s single-instance check, and the MCP server, QoL-22,
architecture.md#ai-access).

Standard library only, and no import of the app's own modules beyond ``APP_NAME``: the MCP server imports this without
loading the store or the API (D-W271)."""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Optional

from alex import APP_NAME

HOST = "127.0.0.1"
DEFAULT_PORT = 8000
PORT_SPAN = 20          # the ports tried (and probed for a running instance): 8000..8019


def port_free(port: int, host: str = HOST) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def is_alex(port: int, timeout: float = 0.6) -> bool:
    """True when ``port`` answers like this app (``GET /api/setup`` names it)."""
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/setup", timeout=timeout) as r:
            return json.load(r).get("app") == APP_NAME
    except (OSError, ValueError, urllib.error.URLError):
        return False


def running_instance(preferred: int = DEFAULT_PORT, span: int = PORT_SPAN) -> Optional[int]:
    """The port of an instance of this app that is already running, if any."""
    for port in range(preferred, preferred + span):
        if not port_free(port) and is_alex(port):
            return port
    return None
