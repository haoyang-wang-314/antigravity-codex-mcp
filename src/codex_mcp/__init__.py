"""Zero-dependency official OpenAI Codex MCP server package."""

from codex_mcp.__version__ import __version__
from codex_mcp.client import CodexAppServerClient
from codex_mcp.discovery import find_codex_exe, read_codex_defaults
from codex_mcp.git_audit import compute_git_delta, get_git_status_map
from codex_mcp.telemetry import TelemetryStore

__all__ = [
    "__version__",
    "CodexAppServerClient",
    "TelemetryStore",
    "find_codex_exe",
    "read_codex_defaults",
    "get_git_status_map",
    "compute_git_delta",
]
