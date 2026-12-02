"""零外部依赖的本地 OpenAI Codex MCP 服务端核心包。"""

from __future__ import annotations

from codex_mcp.__version__ import __version__
from codex_mcp.client import CodexAppServerClient
from codex_mcp.discovery import find_codex_exe, read_codex_defaults
from codex_mcp.git_audit import compute_git_delta, get_git_status_map
from codex_mcp.telemetry import TelemetryStore

# 对外公开的核心符号列表
__all__: list[str] = [
    "__version__",
    "CodexAppServerClient",
    "TelemetryStore",
    "find_codex_exe",
    "read_codex_defaults",
    "get_git_status_map",
    "compute_git_delta",
]
