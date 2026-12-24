#!/usr/bin/env python3
"""The local MCP server of The ALEX Planner, for Claude Desktop and Claude Code (QoL-22,
docs/architecture.md#ai-access).

    python mcp_server.py        the AI app starts it (stdio); see docs/ai-access.md for the one-line setup

It only talks to the running app's API on 127.0.0.1 (and starts the app in the background, without a window, when it
isn't running). Settings → AI access in the app turns it off or makes it read only.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from alex.mcp_server import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
