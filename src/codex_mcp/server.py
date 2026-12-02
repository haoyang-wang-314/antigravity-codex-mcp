"""Zero-dependency Python stdio MCP server bridging Antigravity to local Codex."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import signal
import sys
import threading
from typing import Any

from codex_mcp import CodexAppServerClient, __version__
from codex_mcp._platform import read_ui_bundle


SERVER_INFO = {"name": "codex-mcp", "version": __version__}

SIDEBAR_URI = "ui://codex/sidebar.html"
DASHBOARD_URI = "ui://codex/dashboard.html"
MIME_MCP_APP = "text/html;profile=mcp-app"
UI_CSP: dict[str, list[str]] = {
    "connectDomains": [],
    "resourceDomains": [],
    "frameDomains": [],
}
UI_RESOURCE_META: dict[str, Any] = {
    "ui": {
        "prefersBorder": False,
        "csp": UI_CSP,
    }
}

MAX_STRUCTURED_BYTES = 512 * 1024
MAX_TEXT_BYTES = 256 * 1024
MAX_STDIO_LINE_BYTES = 16 * 1024 * 1024

_TASK_TOOLS = frozenset({"codex_ask", "codex_run_task"})

RESOURCES: list[dict[str, Any]] = [
    {
        "uri": SIDEBAR_URI,
        "name": "Codex Execution Status",
        "description": "Minimalist right-pane execution monitor showing live 4-state morphing particle orb, progress, and step checklist.",
        "mimeType": MIME_MCP_APP,
        "_meta": UI_RESOURCE_META,
    },
    {
        "uri": DASHBOARD_URI,
        "name": "Codex Monitor",
        "description": "Full global dashboard for local official Codex quota (5h/weekly), token telemetry, 7-day trends, history, and threads.",
        "mimeType": MIME_MCP_APP,
        "_meta": UI_RESOURCE_META,
    },
]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "codex_list_models",
        "description": (
            "List locally available OpenAI Codex models, supported reasoning efforts, "
            "configured default model/effort, and detected codex executable path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "codex_ask",
        "description": (
            "Ask local Codex a read-only question, architectural second opinion, "
            "root-cause diagnosis, or code review. Always returns the exact Codex model "
            "and reasoning effort used, plus thread_id for follow-up turns."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "minLength": 1},
                "model": {"type": "string", "description": "Optional Codex model id."},
                "reasoning_effort": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "xhigh", "max", "ultra"],
                    "description": "Optional reasoning effort level.",
                },
                "thread_id": {"type": "string", "description": "Optional existing thread_id for multi-turn follow-up."},
                "cwd": {"type": "string", "description": "Optional working directory for read-only inspection."},
                "timeout_sec": {
                    "type": "number",
                    "minimum": 10,
                    "maximum": 3600,
                    "default": 600,
                    "description": "Idle timeout in seconds (auto-extends while Codex emits progress events).",
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": True,
        },
    },
    {
        "name": "codex_run_task",
        "description": (
            "Delegate a coding task to local Codex sequentially in the given workspace cwd "
            "(defaults to sandbox='workspace-write'). Returns the exact Codex model and "
            "reasoning effort used, thread_id, summary text, changed_files, and diff_stat. "
            "For tasks likely to exceed ~2 minutes (scaffolding, dependency sync, large refactors), "
            "prefer codex_start_task + codex_task_status to avoid MCP client RPC timeouts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "minLength": 1},
                "cwd": {"type": "string", "minLength": 1, "description": "Target workspace directory path."},
                "model": {"type": "string", "description": "Optional Codex model id."},
                "reasoning_effort": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "xhigh", "max", "ultra"],
                    "description": "Optional reasoning effort level.",
                },
                "sandbox": {
                    "type": "string",
                    "enum": ["workspace-write", "read-only"],
                    "default": "workspace-write",
                },
                "thread_id": {"type": "string", "description": "Optional existing thread_id for rework/follow-up."},
                "timeout_sec": {
                    "type": "number",
                    "minimum": 10,
                    "maximum": 3600,
                    "default": 900,
                    "description": "Idle timeout in seconds (auto-extends while Codex emits progress events).",
                },
            },
            "required": ["prompt", "cwd"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "codex_start_task",
        "description": (
            "Start a long-running local Codex coding task asynchronously in the background. "
            "Returns job_id immediately so progress can be polled via codex_task_status."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "minLength": 1},
                "cwd": {"type": "string", "minLength": 1},
                "model": {"type": "string"},
                "reasoning_effort": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "xhigh", "max", "ultra"],
                },
                "sandbox": {
                    "type": "string",
                    "enum": ["workspace-write", "read-only"],
                    "default": "workspace-write",
                },
                "thread_id": {"type": "string"},
                "timeout_sec": {
                    "type": "number",
                    "minimum": 10,
                    "maximum": 7200,
                    "default": 1800,
                    "description": "Idle timeout in seconds (auto-extends while Codex emits progress events).",
                },
            },
            "required": ["prompt", "cwd"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "openWorldHint": True,
        },
    },
    {
        "name": "codex_task_status",
        "description": "Check the status, active Codex model/effort, progress, or final result of an async job.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "minLength": 1},
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "codex_cancel_task",
        "description": "Cancel a running async Codex background job.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "minLength": 1},
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "codex_manage_threads",
        "description": "List active Codex threads, close a tracked thread, or reset the persistent app-server process.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "close", "reset"]},
                "thread_id": {"type": "string"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "codex_open_monitor",
        "description": "Open the full global Codex Monitor dashboard showing 5h/weekly quota, model usage, tokens, 7-day trends, and call history.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 60},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
        "_meta": {
            "ui": {"resourceUri": DASHBOARD_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "global", "title": "Codex Monitor"},
                ]
            },
        },
    },
    {
        "name": "codex_open_status",
        "description": "Open the minimalist right-pane Codex execution status monitor showing only live task progress and steps.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
        "_meta": {
            "ui": {"resourceUri": SIDEBAR_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "aux_pane", "title": "Codex Status"},
                ]
            },
        },
    },
    {
        "name": "codex_get_telemetry",
        "description": "App-only tool: fetch current Codex active calls, summary stats, and call history.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 60},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "codex_clear_telemetry",
        "description": "App-only tool: clear persisted Codex call telemetry history.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "openWorldHint": False,
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "codex_app_health",
        "description": "App-only tool: inspect official local Codex protocol health, auth mode, binary path, and UI bundle status.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "codex_app_quota",
        "description": "App-only tool: fetch official 5-hour and weekly Codex subscription rate limits via account/rateLimits/read.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
]

for public_name, app_name in (("codex_list_models", "codex_app_models"), ("codex_manage_threads", "codex_app_threads")):
    public_tool = next(tool for tool in TOOLS if tool["name"] == public_name)
    TOOLS.append({**public_tool, "name": app_name, "_meta": {"ui": {"visibility": ["app"]}}})


_STDOUT_LOCK = threading.Lock()


def _write_stdout(message: dict[str, Any]) -> None:
    payload = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
    with _STDOUT_LOCK:
        try:
            sys.stdout.buffer.write(payload)
            sys.stdout.buffer.flush()
        except (BrokenPipeError, OSError):
            pass


def _encoded_size(data: Any) -> int:
    return len(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _bound_structured_content(data: dict[str, Any]) -> dict[str, Any]:
    if _encoded_size(data) <= MAX_STRUCTURED_BYTES:
        return data

    bounded = dict(data)
    if isinstance(bounded.get("text"), str) and len(bounded["text"]) > 8000:
        bounded["text"] = bounded["text"][:8000] + "\n...[truncated for UI]"
    if isinstance(bounded.get("diff_stat"), str) and len(bounded["diff_stat"]) > 4000:
        bounded["diff_stat"] = bounded["diff_stat"][:4000] + "\n...[truncated]"
    if isinstance(bounded.get("changed_files"), list) and len(bounded["changed_files"]) > 200:
        bounded["changed_files"] = bounded["changed_files"][:200]
        bounded["changed_files_truncated"] = True

    if _encoded_size(bounded) <= MAX_STRUCTURED_BYTES:
        return bounded

    if isinstance(bounded.get("history"), list):
        compact_history: list[dict[str, Any]] = []
        for item in bounded["history"]:
            if not isinstance(item, dict):
                continue
            copy_item = dict(item)
            copy_item.pop("steps", None)
            for field, limit in (("prompt_preview", 120), ("summary_preview", 200), ("diff_stat", 300), ("error", 200)):
                if isinstance(copy_item.get(field), str) and len(copy_item[field]) > limit:
                    copy_item[field] = copy_item[field][:limit] + "..."
            if isinstance(copy_item.get("changed_files"), list) and len(copy_item["changed_files"]) > 20:
                copy_item["changed_files"] = copy_item["changed_files"][:20]
            compact_history.append(copy_item)
        bounded["history"] = compact_history
        while bounded["history"] and _encoded_size(bounded) > MAX_STRUCTURED_BYTES:
            bounded["history"].pop()
            bounded["history_truncated"] = True

    if _encoded_size(bounded) <= MAX_STRUCTURED_BYTES:
        return bounded

    if isinstance(bounded.get("text"), str) and len(bounded["text"]) > 1000:
        bounded["text"] = bounded["text"][:1000] + "\n...[truncated]"
    if isinstance(bounded.get("diff_stat"), str) and len(bounded["diff_stat"]) > 500:
        bounded["diff_stat"] = bounded["diff_stat"][:500] + "\n...[truncated]"
    if isinstance(bounded.get("changed_files"), list):
        while bounded["changed_files"] and _encoded_size(bounded) > MAX_STRUCTURED_BYTES:
            bounded["changed_files"].pop()
            bounded["changed_files_truncated"] = True

    return bounded


def _bound_text_output(text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= MAX_TEXT_BYTES:
        return text
    suffix = "\n...[truncated]"
    budget = max(64, MAX_TEXT_BYTES - len(suffix.encode("utf-8")))
    return encoded[:budget].decode("utf-8", errors="ignore") + suffix


def _format_monitor_summary(data: dict[str, Any]) -> dict[str, Any]:
    stats = data.get("stats") or {}
    active = data.get("active_calls") or []
    summary: dict[str, Any] = {
        "active_count": len(active),
        "stats": {
            "today_calls": stats.get("today_calls", 0),
            "total_calls": stats.get("total_calls", 0),
            "success_count": stats.get("success_count", 0),
            "failed_count": stats.get("failed_count", 0),
            "avg_duration_ms": stats.get("avg_duration_ms", 0),
            "p95_duration_ms": stats.get("p95_duration_ms", 0),
            "total_tokens": stats.get("total_tokens", 0),
            "cache_hit_rate": stats.get("cache_hit_rate", 0.0),
        },
    }
    quota = data.get("quota")
    if isinstance(quota, dict):
        summary["quota"] = {
            "available": quota.get("available"),
            "mode": quota.get("mode"),
            "plan_type": quota.get("plan_type"),
            "primary_remaining_percent": (quota.get("primary") or {}).get("remaining_percent"),
            "secondary_remaining_percent": (quota.get("secondary") or {}).get("remaining_percent"),
        }
    return summary


def _format_tool_output(tool_name: str, data: dict[str, Any]) -> str:
    if tool_name in {"codex_list_models", "codex_app_models"}:
        header = (
            f"[Codex Default Model: {data.get('configured_default_model') or 'unknown'} | "
            f"Default Reasoning: {data.get('configured_default_reasoning_effort') or 'unknown'} | "
            f"Binary: {data.get('codex_exe')}]"
        )
    elif tool_name in {"codex_manage_threads", "codex_app_threads"}:
        header = f"[Codex Threads Action: {data.get('action')}]"
    elif tool_name in {"codex_open_monitor", "codex_open_status", "codex_get_telemetry"}:
        stats = data.get("stats") or {}
        active = data.get("active_calls") or []
        header = (
            f"[Codex Monitor | Active: {len(active)} | "
            f"Today: {stats.get('today_calls', 0)} | Total: {stats.get('total_calls', 0)} | "
            f"Tokens: {stats.get('total_tokens', 0)}]"
        )
        if tool_name in {"codex_open_monitor", "codex_open_status"}:
            # Never leak historical prompts/summaries/errors back into LLM context.
            summary = _format_monitor_summary(data)
            return _bound_text_output(
                f"{header}\n{json.dumps(summary, ensure_ascii=False, separators=(',', ':'))}"
            )
    elif tool_name == "codex_clear_telemetry":
        header = "[Codex Telemetry Cleared]"
    elif tool_name == "codex_app_health":
        status = "OK" if data.get("ok") else "DEGRADED"
        header = (
            f"[Codex Health: {status} | Protocol: {data.get('protocol') or 'official'} | "
            f"Auth: {data.get('auth_mode') or 'unknown'}]"
        )
    elif tool_name == "codex_app_quota":
        p = (data.get("primary") or {}).get("remaining_percent")
        s = (data.get("secondary") or {}).get("remaining_percent")
        header = f"[Codex Quota | 5h Remaining: {p}% | Weekly Remaining: {s}%]"
    else:
        model = data.get("model") or "unknown"
        effort = data.get("reasoning_effort") or "unknown"
        sandbox = data.get("sandbox") or "unknown"
        thread_id = data.get("thread_id") or "pending"
        header = f"[Codex Model: {model} | Reasoning: {effort} | Sandbox: {sandbox} | Thread: {thread_id}]"

    compact = {k: v for k, v in data.items() if k != "steps"}
    return _bound_text_output(f"{header}\n{json.dumps(compact, ensure_ascii=False, separators=(',', ':'))}")


def _read_ui_resource(uri: str) -> str:
    uri_map = {
        SIDEBAR_URI: "sidebar",
        DASHBOARD_URI: "dashboard",
    }
    bundle_name = uri_map.get(uri)
    if bundle_name is None:
        raise LookupError(f"Unknown UI resource: {uri}")
    return read_ui_bundle(bundle_name)


def _require_str(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Parameter '{key}' must be a non-empty string.")
    return val


def _optional_timeout(args: dict[str, Any], maximum: float) -> float | None:
    raw = args.get("timeout_sec")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError("Parameter 'timeout_sec' must be a number.")
    if raw < 10 or raw > maximum:
        raise ValueError(f"Parameter 'timeout_sec' must be between 10 and {int(maximum)}.")
    return float(raw)


def _call_tool(client: CodexAppServerClient, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name in {"codex_list_models", "codex_app_models"}:
        return client.list_models()
    if name == "codex_ask":
        return client.ask(
            prompt=_require_str(args, "prompt"),
            model=args.get("model"),
            reasoning_effort=args.get("reasoning_effort"),
            thread_id=args.get("thread_id"),
            cwd=args.get("cwd"),
            timeout_sec=_optional_timeout(args, 3600),
        )
    if name == "codex_run_task":
        return client.run_task(
            prompt=_require_str(args, "prompt"),
            cwd=_require_str(args, "cwd"),
            model=args.get("model"),
            reasoning_effort=args.get("reasoning_effort"),
            sandbox=args.get("sandbox", "workspace-write"),
            thread_id=args.get("thread_id"),
            timeout_sec=_optional_timeout(args, 3600),
        )
    if name == "codex_start_task":
        return client.start_task(
            prompt=_require_str(args, "prompt"),
            cwd=_require_str(args, "cwd"),
            model=args.get("model"),
            reasoning_effort=args.get("reasoning_effort"),
            sandbox=args.get("sandbox", "workspace-write"),
            thread_id=args.get("thread_id"),
            timeout_sec=_optional_timeout(args, 7200),
        )
    if name == "codex_task_status":
        return client.task_status(job_id=_require_str(args, "job_id"))
    if name == "codex_cancel_task":
        return client.cancel_task(job_id=_require_str(args, "job_id"))
    if name in {"codex_manage_threads", "codex_app_threads"}:
        return client.manage_threads(
            action=_require_str(args, "action"),
            thread_id=args.get("thread_id"),
        )
    if name in {"codex_open_monitor", "codex_open_status", "codex_get_telemetry"}:
        raw_limit = args.get("limit")
        if raw_limit is None:
            limit = 60
        elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit < 1 or raw_limit > 200:
            raise ValueError("Parameter 'limit' must be an integer between 1 and 200.")
        else:
            limit = raw_limit
        return client.get_telemetry(limit=limit)
    if name == "codex_clear_telemetry":
        return client.clear_telemetry()
    if name == "codex_app_health":
        return client.run_doctor()
    if name == "codex_app_quota":
        return client.get_rate_limits(force=bool(args.get("force", False)))
    raise LookupError(f"Unknown tool: {name}")


def handle_message(client: CodexAppServerClient, message: dict[str, Any]) -> dict[str, Any]:
    method = message.get("method")
    params = message.get("params") or {}

    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2025-03-26"),
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": SERVER_INFO,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "resources/list":
        return {"resources": RESOURCES}
    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise ValueError("Invalid resources/read uri.")
        html = _read_ui_resource(uri)
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": MIME_MCP_APP,
                    "text": html,
                    "_meta": UI_RESOURCE_META,
                }
            ]
        }
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(args, dict):
            raise ValueError("Invalid tools/call parameters.")
        try:
            data = _call_tool(client, name, args)
            return {
                "content": [{"type": "text", "text": _format_tool_output(name, data)}],
                "structuredContent": _bound_structured_content(data),
            }
        except (RuntimeError, ValueError, FileNotFoundError) as exc:
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}

    raise LookupError(f"Unknown MCP method: {method}")


def _dispatch_request(client: CodexAppServerClient, message: dict[str, Any]) -> None:
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
    try:
        reply["result"] = handle_message(client, message)
    except LookupError as exc:
        reply["error"] = {"code": -32601, "message": str(exc)}
    except ValueError as exc:
        reply["error"] = {"code": -32602, "message": str(exc)}
    except Exception as exc:
        reply["error"] = {"code": -32603, "message": f"CodexMCP internal error: {exc}"}
    _write_stdout(reply)


def _read_bounded_stdin_line() -> tuple[bytes | None, bool]:
    """Read one line from stdin bounded to MAX_STDIO_LINE_BYTES. Returns (line, oversized)."""
    raw = sys.stdin.buffer.readline(MAX_STDIO_LINE_BYTES + 1)
    if not raw:
        return None, False
    if len(raw) > MAX_STDIO_LINE_BYTES and not raw.endswith(b"\n"):
        while True:
            chunk = sys.stdin.buffer.readline(65536)
            if not chunk or chunk.endswith(b"\n"):
                break
        return b"", True
    return raw, False


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="codex-mcp",
        description="Zero-dependency local OpenAI Codex stdio MCP server.",
    )
    parser.add_argument("--doctor", action="store_true", help="Run diagnostics and exit.")
    parser.add_argument("--data-dir", help="Directory for local telemetry and quota cache files.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    client = CodexAppServerClient(data_dir=args.data_dir)

    if args.doctor:
        try:
            report = client.run_doctor()
            print(json.dumps(report, indent=2))
            return 0 if report["ok"] else 1
        finally:
            client.shutdown()

    stop_event = threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()
        client.shutdown()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

    try:
        with (
            ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-task") as task_pool,
            ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-ctrl") as control_pool,
        ):
            while not stop_event.is_set():
                raw_line, oversized = _read_bounded_stdin_line()
                if raw_line is None:
                    break
                if oversized:
                    _write_stdout(
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {
                                "code": -32600,
                                "message": f"Request line exceeds {MAX_STDIO_LINE_BYTES} byte limit.",
                            },
                        }
                    )
                    continue
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    _write_stdout(
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": "Invalid JSON."},
                        }
                    )
                    continue

                if not isinstance(message, dict) or "id" not in message:
                    continue

                if message.get("method") == "tools/call":
                    tool_name = (message.get("params") or {}).get("name")
                    pool = task_pool if tool_name in _TASK_TOOLS else control_pool
                    pool.submit(_dispatch_request, client, message)
                else:
                    _dispatch_request(client, message)
    finally:
        client.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
