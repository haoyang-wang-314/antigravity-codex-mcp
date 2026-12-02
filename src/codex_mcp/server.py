"""零外部依赖的 Python stdio MCP 服务端，将 Antigravity 编排器桥接到本地官方 Codex。"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from types import FrameType
from typing import Any, Final, cast

from codex_mcp import CodexAppServerClient, __version__
from codex_mcp._platform import read_ui_bundle

# MCP 服务端基础标识信息
SERVER_INFO: Final[dict[str, str]] = {"name": "codex-mcp", "version": __version__}

# MCP App 内嵌面板的资源 URI、MIME 类型及严格无外链的 CSP 策略
SIDEBAR_URI: Final[str] = "ui://codex/sidebar.html"
DASHBOARD_URI: Final[str] = "ui://codex/dashboard.html"
MIME_MCP_APP: Final[str] = "text/html;profile=mcp-app"
UI_CSP: Final[dict[str, list[str]]] = {
    "connectDomains": [],
    "resourceDomains": [],
    "frameDomains": [],
}
UI_RESOURCE_META: Final[dict[str, Any]] = {
    "ui": {
        "prefersBorder": False,
        "csp": UI_CSP,
    }
}

# 防止响应体与标准输入帧过大导致客户端卡死或内存膨胀的字节上限
MAX_STRUCTURED_BYTES: Final[int] = 512 * 1024
MAX_TEXT_BYTES: Final[int] = 256 * 1024
MAX_STDIO_LINE_BYTES: Final[int] = 16 * 1024 * 1024

# 耗时任务型工具集合：路由到独立任务线程池，防止阻塞状态查询/取消等控制面请求
_TASK_TOOLS: Final[frozenset[str]] = frozenset({"codex_ask", "codex_run_task"})

# 对外声明的 MCP App HTML UI 资源列表
RESOURCES: list[dict[str, Any]] = [
    {
        "uri": SIDEBAR_URI,
        "name": "Codex Execution Status",
        "description": (
            "Minimalist right-pane execution monitor showing live 7-state morphing particle orb, "
            "progress, and step checklist."
        ),
        "mimeType": MIME_MCP_APP,
        "_meta": UI_RESOURCE_META,
    },
    {
        "uri": DASHBOARD_URI,
        "name": "Codex Monitor",
        "description": (
            "Full global dashboard for local official Codex quota (5h/weekly), token telemetry, "
            "7-day trends, history, and threads."
        ),
        "mimeType": MIME_MCP_APP,
        "_meta": UI_RESOURCE_META,
    },
]

# 对外暴露给模型与 MCP App 面板的全部工具 Schema 定义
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
                "thread_id": {
                    "type": "string",
                    "description": "Optional existing thread_id for multi-turn follow-up.",
                },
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
                "thread_id": {
                    "type": "string",
                    "description": "Optional existing thread_id for rework/follow-up.",
                },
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
        "description": (
            "Open the full global Codex Monitor dashboard showing 5h/weekly quota, "
            "model usage, tokens, 7-day trends, and call history."
        ),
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
        "description": (
            "Open the minimalist right-pane Codex execution status monitor showing only live task progress and steps."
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
        "description": (
            "App-only tool: inspect official local Codex protocol health, auth mode, binary path, and UI bundle status."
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
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "codex_app_quota",
        "description": (
            "App-only tool: fetch official 5-hour and weekly Codex subscription rate limits "
            "via account/rateLimits/read."
        ),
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

# 为模型可见工具注册仅供 MCP App 面板内部调用的 app-only 镜像工具名
for _public_name, _app_name in (
    ("codex_list_models", "codex_app_models"),
    ("codex_manage_threads", "codex_app_threads"),
):
    _public_tool = next(tool for tool in TOOLS if tool["name"] == _public_name)
    TOOLS.append({**_public_tool, "name": _app_name, "_meta": {"ui": {"visibility": ["app"]}}})


# 串行化写入 stdout，避免多线程并发回复时 JSON-RPC 行交叉错乱
_STDOUT_LOCK: Final[threading.Lock] = threading.Lock()


@dataclass(frozen=True)
class _CliArgs:
    """解析后的命令行参数结构体。"""

    doctor: bool
    data_dir: str | None


def _as_dict(value: Any) -> dict[str, Any]:
    """将动态 JSON 值安全窄化为 `dict[str, Any]`，非字典时返回空字典。"""
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    """将动态 JSON 值安全窄化为 `list[Any]`，非列表时返回空列表。"""
    return cast(list[Any], value) if isinstance(value, list) else []


def _as_str(value: Any) -> str | None:
    """若值为字符串则返回自身，否则返回 `None`。"""
    return value if isinstance(value, str) else None


def _write_stdout(message: dict[str, Any]) -> None:
    """线程安全地将单条 JSON-RPC 消息编码为 UTF-8 JSON 行写入标准输出。"""
    payload = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
    with _STDOUT_LOCK:
        try:
            sys.stdout.buffer.write(payload)
            sys.stdout.buffer.flush()
        except (BrokenPipeError, OSError):
            pass


def _encoded_size(data: Any) -> int:
    """计算任意 JSON 可序列化对象编码为 UTF-8 后的字节大小。"""
    return len(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _trim_task_payload(
    obj: dict[str, Any],
    *,
    text_limit: int,
    diff_limit: int,
    files_limit: int,
    text_suffix: str,
) -> None:
    """就地裁剪单个任务载荷中的 `text`、`diff_stat`、`changed_files` 与长错误信息。"""
    text_val = obj.get("text")
    if isinstance(text_val, str) and len(text_val) > text_limit:
        obj["text"] = text_val[:text_limit] + text_suffix
        obj["text_truncated"] = True
    diff_val = obj.get("diff_stat")
    if isinstance(diff_val, str) and len(diff_val) > diff_limit:
        obj["diff_stat"] = diff_val[:diff_limit] + "\n...[truncated]"
    files_val = obj.get("changed_files")
    if isinstance(files_val, list) and len(cast(list[Any], files_val)) > files_limit:
        obj["changed_files"] = cast(list[Any], files_val)[:files_limit]
        obj["changed_files_truncated"] = True


def _shrink_files_to_budget(bounded: dict[str, Any], target: dict[str, Any]) -> None:
    """按字节预算从尾部收缩指定载荷中的 `changed_files` 列表。"""
    files_val = target.get("changed_files")
    if isinstance(files_val, list):
        files_list = list(cast(list[Any], files_val))
        target["changed_files"] = files_list
        while files_list and _encoded_size(bounded) > MAX_STRUCTURED_BYTES:
            files_list.pop()
            target["changed_files_truncated"] = True


def _bound_structured_content(data: dict[str, Any]) -> dict[str, Any]:
    """按分级裁剪策略将 `structuredContent`（含异步任务嵌套 `result`）严格控制在 `MAX_STRUCTURED_BYTES` 以内。"""
    if _encoded_size(data) <= MAX_STRUCTURED_BYTES:
        return data

    bounded = dict(data)
    nested_result: dict[str, Any] | None = None
    raw_result = bounded.get("result")
    if isinstance(raw_result, dict):
        nested_result = dict(cast(dict[str, Any], raw_result))
        bounded["result"] = nested_result

    # 第一阶段：裁剪顶层与嵌套 result 的大文本、diff 与文件列表
    _trim_task_payload(
        bounded, text_limit=8000, diff_limit=4000, files_limit=200, text_suffix="\n...[truncated for UI]"
    )
    if nested_result is not None:
        _trim_task_payload(
            nested_result, text_limit=8000, diff_limit=4000, files_limit=200, text_suffix="\n...[truncated for UI]"
        )

    if _encoded_size(bounded) <= MAX_STRUCTURED_BYTES:
        return bounded

    # 第二阶段：压缩历史调用条目中的长字段，必要时从尾部逐条丢弃
    raw_history = bounded.get("history")
    if isinstance(raw_history, list):
        compact_history: list[dict[str, Any]] = []
        for raw_item in cast(list[Any], raw_history):
            if not isinstance(raw_item, dict):
                continue
            copy_item = dict(cast(dict[str, Any], raw_item))
            copy_item.pop("steps", None)
            for field, limit in (
                ("prompt_preview", 120),
                ("summary_preview", 200),
                ("diff_stat", 300),
                ("error", 200),
            ):
                field_val = copy_item.get(field)
                if isinstance(field_val, str) and len(field_val) > limit:
                    copy_item[field] = field_val[:limit] + "..."
            item_files = copy_item.get("changed_files")
            if isinstance(item_files, list) and len(cast(list[Any], item_files)) > 20:
                copy_item["changed_files"] = cast(list[Any], item_files)[:20]
            compact_history.append(copy_item)
        bounded["history"] = compact_history
        while compact_history and _encoded_size(bounded) > MAX_STRUCTURED_BYTES:
            compact_history.pop()
            bounded["history_truncated"] = True

    if _encoded_size(bounded) <= MAX_STRUCTURED_BYTES:
        return bounded

    # 第三阶段：激进截断顶层与嵌套 result 的正文、diff、文件列表、步骤与错误字段
    _trim_task_payload(bounded, text_limit=1000, diff_limit=500, files_limit=50, text_suffix="\n...[truncated]")
    _shrink_files_to_budget(bounded, bounded)
    if nested_result is not None:
        _trim_task_payload(
            nested_result, text_limit=1000, diff_limit=500, files_limit=50, text_suffix="\n...[truncated]"
        )
        _shrink_files_to_budget(bounded, nested_result)

    if _encoded_size(bounded) <= MAX_STRUCTURED_BYTES:
        return bounded

    # 第四阶段：裁剪辅助长字段并在极端情况下回退到保证不越界的最小封包
    if isinstance(bounded.get("active_calls"), list):
        compact_active: list[dict[str, Any]] = []
        for raw_call in cast(list[Any], bounded["active_calls"]):
            if not isinstance(raw_call, dict):
                continue
            call_copy = dict(cast(dict[str, Any], raw_call))
            call_copy["steps"] = []
            for field, limit in (("prompt_preview", 120), ("progress_note", 120)):
                field_val = call_copy.get(field)
                if isinstance(field_val, str) and len(field_val) > limit:
                    call_copy[field] = field_val[:limit] + "..."
            compact_active.append(call_copy)
        bounded["active_calls"] = compact_active
        while compact_active and _encoded_size(bounded) > MAX_STRUCTURED_BYTES:
            compact_active.pop()
            bounded["active_calls_truncated"] = True

    bounded.pop("steps", None)
    for field, limit in (("progress_note", 200), ("error", 1000)):
        val = bounded.get(field)
        if isinstance(val, str) and len(val) > limit:
            bounded[field] = val[:limit] + "...[truncated]"
    if nested_result is not None and _encoded_size(bounded) > MAX_STRUCTURED_BYTES:
        bounded["result"] = {
            "status": _as_str(nested_result.get("status")),
            "thread_id": (_as_str(nested_result.get("thread_id")) or "")[:256] or None,
            "turn_id": (_as_str(nested_result.get("turn_id")) or "")[:256] or None,
            "model": (_as_str(nested_result.get("model")) or "")[:256] or None,
            "reasoning_effort": (_as_str(nested_result.get("reasoning_effort")) or "")[:64] or None,
            "truncated": True,
        }
        bounded["structured_content_truncated"] = True

    if _encoded_size(bounded) <= MAX_STRUCTURED_BYTES:
        return bounded

    # 若为遥测快照结构，优先保留面板可渲染的最小合法快照骨架
    if "active_calls" in bounded and "history" in bounded and isinstance(bounded.get("stats"), dict):
        stats = _as_dict(bounded.get("stats"))
        telemetry_minimal: dict[str, Any] = {
            "active_calls": [],
            "stats": {
                "today_calls": stats.get("today_calls", 0),
                "total_calls": stats.get("total_calls", 0),
                "success_count": stats.get("success_count", 0),
                "failed_count": stats.get("failed_count", 0),
                "avg_duration_ms": stats.get("avg_duration_ms", 0),
                "p95_duration_ms": stats.get("p95_duration_ms", 0),
                "daily_7d": [],
                "total_tokens": stats.get("total_tokens", 0),
                "input_tokens": stats.get("input_tokens", 0),
                "cached_input_tokens": stats.get("cached_input_tokens", 0),
                "output_tokens": stats.get("output_tokens", 0),
                "reasoning_output_tokens": stats.get("reasoning_output_tokens", 0),
                "cache_hit_rate": stats.get("cache_hit_rate", 0.0),
                "by_model": [],
            },
            "history": [],
            "defaults": {},
            "structured_content_truncated": True,
        }
        if _encoded_size(telemetry_minimal) <= MAX_STRUCTURED_BYTES:
            return telemetry_minimal

    minimal: dict[str, Any] = {}
    for key in ("job_id", "status", "model", "reasoning_effort", "sandbox", "thread_id", "turn_id", "elapsed_ms"):
        if key not in bounded:
            continue
        val = bounded[key]
        if isinstance(val, str):
            minimal[key] = val[:256]
        elif isinstance(val, (int, float, bool)) or val is None:
            minimal[key] = val
    minimal["structured_content_truncated"] = True
    if _encoded_size(minimal) <= MAX_STRUCTURED_BYTES:
        return minimal
    return {"structured_content_truncated": True}


def _bound_text_output(text: str) -> str:
    """按 UTF-8 字节预算安全截断工具文本输出，避免切碎多字节字符。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= MAX_TEXT_BYTES:
        return text
    suffix = "\n...[truncated]"
    budget = max(64, MAX_TEXT_BYTES - len(suffix.encode("utf-8")))
    return encoded[:budget].decode("utf-8", errors="ignore") + suffix


def _format_monitor_summary(data: dict[str, Any]) -> dict[str, Any]:
    """提取脱敏后的监控汇总统计（不含历史提示词、摘要与错误原文），用于返回给 LLM 上下文。"""
    stats = _as_dict(data.get("stats"))
    active = _as_list(data.get("active_calls"))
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
    raw_quota = data.get("quota")
    if isinstance(raw_quota, dict):
        quota = cast(dict[str, Any], raw_quota)
        summary["quota"] = {
            "available": quota.get("available"),
            "mode": quota.get("mode"),
            "plan_type": quota.get("plan_type"),
            "primary_remaining_percent": _as_dict(quota.get("primary")).get("remaining_percent"),
            "secondary_remaining_percent": _as_dict(quota.get("secondary")).get("remaining_percent"),
        }
    return summary


def _format_tool_output(tool_name: str, data: dict[str, Any]) -> str:
    """为各 MCP 工具格式化带结构化摘要头的紧凑文本响应。"""
    if tool_name in {"codex_list_models", "codex_app_models"}:
        header = (
            f"[Codex Default Model: {data.get('configured_default_model') or 'unknown'} | "
            f"Default Reasoning: {data.get('configured_default_reasoning_effort') or 'unknown'} | "
            f"Binary: {data.get('codex_exe')}]"
        )
    elif tool_name in {"codex_manage_threads", "codex_app_threads"}:
        header = f"[Codex Threads Action: {data.get('action')}]"
    elif tool_name in {"codex_open_monitor", "codex_open_status", "codex_get_telemetry"}:
        stats = _as_dict(data.get("stats"))
        active = _as_list(data.get("active_calls"))
        header = (
            f"[Codex Monitor | Active: {len(active)} | "
            f"Today: {stats.get('today_calls', 0)} | Total: {stats.get('total_calls', 0)} | "
            f"Tokens: {stats.get('total_tokens', 0)}]"
        )
        if tool_name in {"codex_open_monitor", "codex_open_status"}:
            # 严禁将历史提示词、摘要或错误详情泄露回 LLM 对话上下文
            summary = _format_monitor_summary(data)
            return _bound_text_output(f"{header}\n{json.dumps(summary, ensure_ascii=False, separators=(',', ':'))}")
    elif tool_name == "codex_clear_telemetry":
        header = "[Codex Telemetry Cleared]"
    elif tool_name == "codex_app_health":
        status = "OK" if data.get("ok") else "DEGRADED"
        header = (
            f"[Codex Health: {status} | Protocol: {data.get('protocol') or 'official'} | "
            f"Auth: {data.get('auth_mode') or 'unknown'}]"
        )
    elif tool_name == "codex_app_quota":
        p = _as_dict(data.get("primary")).get("remaining_percent")
        s = _as_dict(data.get("secondary")).get("remaining_percent")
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
    """按 MCP 资源 URI 读取对应的预构建 HTML 面板文件。"""
    uri_map = {
        SIDEBAR_URI: "sidebar",
        DASHBOARD_URI: "dashboard",
    }
    bundle_name = uri_map.get(uri)
    if bundle_name is None:
        raise LookupError(f"Unknown UI resource: {uri}")
    return read_ui_bundle(bundle_name)


def _require_str(args: dict[str, Any], key: str) -> str:
    """校验必填字符串参数为非空字符串，否则抛出 `ValueError`。"""
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Parameter '{key}' must be a non-empty string.")
    return val


def _optional_str(args: dict[str, Any], key: str) -> str | None:
    """校验可选字符串参数；为 `None` 或仅含空白字符时返回 `None`，非字符串时抛出 `ValueError`。"""
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValueError(f"Parameter '{key}' must be a string.")
    cleaned = val.strip()
    return cleaned or None


def _optional_timeout(args: dict[str, Any], maximum: float) -> float | None:
    """校验可选超时参数 `timeout_sec` 处于 `[10, maximum]` 数值区间内。"""
    raw = args.get("timeout_sec")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError("Parameter 'timeout_sec' must be a number.")
    if raw < 10 or raw > maximum:
        raise ValueError(f"Parameter 'timeout_sec' must be between 10 and {int(maximum)}.")
    return float(raw)


def _call_tool(client: CodexAppServerClient, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """根据工具名称校验入参并分发到对应的 `CodexAppServerClient` 方法。"""
    if name in {"codex_list_models", "codex_app_models"}:
        return client.list_models()
    if name == "codex_ask":
        return client.ask(
            prompt=_require_str(args, "prompt"),
            model=_optional_str(args, "model"),
            reasoning_effort=_optional_str(args, "reasoning_effort"),
            thread_id=_optional_str(args, "thread_id"),
            cwd=_optional_str(args, "cwd"),
            timeout_sec=_optional_timeout(args, 3600),
        )
    if name in {"codex_run_task", "codex_start_task"}:
        sandbox = _optional_str(args, "sandbox") or "workspace-write"
        run_inline = name == "codex_run_task"
        task = client.run_task if run_inline else client.start_task
        return task(
            prompt=_require_str(args, "prompt"),
            cwd=_require_str(args, "cwd"),
            model=_optional_str(args, "model"),
            reasoning_effort=_optional_str(args, "reasoning_effort"),
            sandbox=sandbox,
            thread_id=_optional_str(args, "thread_id"),
            timeout_sec=_optional_timeout(args, 3600 if run_inline else 7200),
        )
    if name == "codex_task_status":
        return client.task_status(job_id=_require_str(args, "job_id"))
    if name == "codex_cancel_task":
        return client.cancel_task(job_id=_require_str(args, "job_id"))
    if name in {"codex_manage_threads", "codex_app_threads"}:
        return client.manage_threads(
            action=_require_str(args, "action"),
            thread_id=_optional_str(args, "thread_id"),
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
        raw_force = args.get("force", False)
        if not isinstance(raw_force, bool):
            raise ValueError("Parameter 'force' must be a boolean.")
        return client.get_rate_limits(force=raw_force)
    raise LookupError(f"Unknown tool: {name}")


def handle_message(client: CodexAppServerClient, message: dict[str, Any]) -> dict[str, Any]:
    """处理单条 MCP JSON-RPC 请求消息并返回结果字典。"""
    method = _as_str(message.get("method"))
    params = _as_dict(message.get("params"))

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
        raw_args = params.get("arguments")
        args: Any = {} if raw_args is None else raw_args
        if not isinstance(name, str) or not isinstance(args, dict):
            raise ValueError("Invalid tools/call parameters.")
        try:
            data = _call_tool(client, name, cast(dict[str, Any], args))
            # 面向模型的面板入口严禁将历史提示词、摘要、目录或错误详情暴露在 structuredContent 中；
            # MCP App 面板会通过 app-only 工具 `codex_get_telemetry` 拉取完整遥测详情。
            structured = (
                _format_monitor_summary(data) if name in {"codex_open_monitor", "codex_open_status"} else data
            )
            return {
                "content": [{"type": "text", "text": _format_tool_output(name, data)}],
                "structuredContent": _bound_structured_content(structured),
            }
        except (RuntimeError, ValueError, FileNotFoundError) as exc:
            # 业务类错误按 MCP 规范以 `isError: True` 返回，便于调用方模型理解并恢复
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}

    raise LookupError(f"Unknown MCP method: {method}")


def _dispatch_request(
    client: CodexAppServerClient,
    message: dict[str, Any],
    stop_event: threading.Event | None = None,
) -> None:
    """执行单个请求并将成功结果或标准 JSON-RPC 错误码写回 stdout。"""
    if stop_event is not None and stop_event.is_set():
        return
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
    """从标准输入读取单行字节流并限制在 `MAX_STDIO_LINE_BYTES` 以内，返回 `(行数据, 是否超长)`。"""
    raw = sys.stdin.buffer.readline(MAX_STDIO_LINE_BYTES + 1)
    if not raw:
        return None, False
    if len(raw) > MAX_STDIO_LINE_BYTES and not raw.endswith(b"\n"):
        # 持续排空超长行的剩余字节，防止污染下一条 JSON-RPC 消息
        while True:
            chunk = sys.stdin.buffer.readline(65536)
            if not chunk or chunk.endswith(b"\n"):
                break
        return b"", True
    return raw, False


def _parse_args(argv: list[str] | None = None) -> _CliArgs:
    """解析 CLI 启动参数（`--doctor`、`--data-dir`、`--version`）。"""
    parser = argparse.ArgumentParser(
        prog="codex-mcp",
        description="Zero-dependency local OpenAI Codex stdio MCP server.",
    )
    parser.add_argument("--doctor", action="store_true", help="Run diagnostics and exit.")
    parser.add_argument("--data-dir", help="Directory for local telemetry and quota cache files.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ns = parser.parse_args(argv)
    return _CliArgs(
        doctor=bool(ns.doctor),
        data_dir=ns.data_dir if isinstance(ns.data_dir, str) else None,
    )


def main(argv: list[str] | None = None) -> int:
    """MCP 服务端 CLI 主入口：支持 `--doctor` 自检模式与标准 stdio JSON-RPC 服务循环。"""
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

    def _on_signal(_signum: int, _frame: FrameType | None) -> None:
        stop_event.set()
        client.shutdown()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

    # 任务池与控制池分离：长任务满载时仍可立即响应状态查询、取消与面板刷新
    task_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-task")
    control_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-ctrl")
    try:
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
                decoded: Any = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                _write_stdout(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "Invalid JSON."},
                    }
                )
                continue

            if not isinstance(decoded, dict) or "id" not in decoded:
                continue
            message = cast(dict[str, Any], decoded)

            if message.get("method") == "tools/call":
                tool_name = _as_str(_as_dict(message.get("params")).get("name"))
                pool = task_pool if tool_name in _TASK_TOOLS else control_pool
                pool.submit(_dispatch_request, client, message, stop_event)
            else:
                _dispatch_request(client, message, stop_event)
    finally:
        # 停机顺序：1) 置位停止标志并取消线程池中尚未开始的排队请求；
        # 2) 永久关闭客户端并终止 Codex 子进程，唤醒在途阻塞工作线程；
        # 3) 等待在途线程回收退出。
        stop_event.set()
        task_pool.shutdown(wait=False, cancel_futures=True)
        control_pool.shutdown(wait=False, cancel_futures=True)
        client.shutdown()
        task_pool.shutdown(wait=True)
        control_pool.shutdown(wait=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
