"""Allow launching via `python -m codex_mcp`."""

from __future__ import annotations

import sys

from codex_mcp.server import main

if __name__ == "__main__":
    sys.exit(main())
