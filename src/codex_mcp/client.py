"""持久化官方 OpenAI Codex `app-server --stdio` 客户端封装模块。

负责管理 Codex 子进程生命周期、JSON-RPC 请求/事件分发、线程隔离与串行锁、
同步/异步任务执行、Git 变更审计以及官方订阅配额的 SWR 本地缓存。
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Final, cast

from codex_mcp.__version__ import __version__
from codex_mcp._platform import (
    assign_process_to_kill_job,
    atomic_write_text,
    close_process_job,
    inspect_ui_bundles,
    popen_kwargs,
    safe_home,
    safe_is_dir,
    safe_is_file,
    terminate_process_tree,
)
from codex_mcp.discovery import CachedModelMetadata, find_codex_exe, read_codex_defaults, resolve_launch_command
from codex_mcp.git_audit import compute_git_delta, get_git_status_map
from codex_mcp.telemetry import TelemetryStore, TokenUsage, normalize_token_usage

# 回调签名类型别名，避免在方法参数中使用宽泛的 Any
ProgressCallback = Callable[[str, str | None, str | None, str | None, str, str | None], None]
MilestoneCallback = Callable[[str, str], None]

# Codex 事件项类型到人类可读标签的映射
_ITEM_LABELS: Final[dict[str, str]] = {
    "commandExecution": "command execution",
    "fileChange": "file changes",
    "reasoning": "reasoning",
    "agentMessage": "agent message",
    "mcpToolCall": "MCP tool call",
    "dynamicToolCall": "dynamic tool call",
    "webSearch": "web search",
    "plan": "plan",
}

# 后台任务表保留上限、最大并发后台任务数、中断确认等待上限与单条 JSON-RPC 帧上限（16 MiB）
MAX_JOBS: Final[int] = 200
MAX_CONCURRENT_ASYNC_TASKS: Final[int] = 8
MAX_RPC_LINE_BYTES: Final[int] = 16 * 1024 * 1024
_INTERRUPT_SETTLE_TIMEOUT_SEC: Final[float] = 2.0
# 处于活跃占槽状态的后台任务集合（工作线程尚未退出，不可被淘汰）
_ACTIVE_JOB_STATUSES: Final[frozenset[str]] = frozenset({"running", "cancelling"})
# 流式进度通知方法集合（命中时刷新空闲超时计时器，总时长硬上限仍独立计时）
_PROGRESS_NOTIFICATION_METHODS: Final[frozenset[str]] = frozenset(
    {
        "thread/tokenUsage/updated",
        "turn/started",
        "turn/diff/updated",
        "turn/plan/updated",
    }
)

# 允许透传给 Codex 子进程的安全配置环境变量白名单
_SAFE_ENV_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        "CODEX_HOME",
        "CODEX_BIN",
        "CODEX_ALLOW_API_KEY",
        "CODEX_DEFAULT_TIMEOUT_SEC",
        "CODEX_ALLOWED_ROOTS",
        "CODEX_MCP_DATA_DIR",
        "CODEX_TELEMETRY_FILE",
        "CODEX_MCP_UI_DIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
    }
)

# 明确剥离的第三方敏感凭据环境变量名，防止泄露到 Codex 子进程
_EXACT_SECRET_ENV_KEYS: Final[frozenset[str]] = frozenset(
    {
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "NPM_TOKEN",
        "PYPI_TOKEN",
        "DATABASE_URL",
        "DOCKER_PASSWORD",
        "DOCKER_TOKEN",
        "SLACK_TOKEN",
        "DISCORD_TOKEN",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "AZURE_CLIENT_SECRET",
        "HF_TOKEN",
        "HUGGING_FACE_HUB_TOKEN",
        "PGPASSWORD",
        "MYSQL_PWD",
    }
)

# 按后缀匹配的敏感凭据环境变量名规则
_SECRET_ENV_SUFFIXES: Final[tuple[str, ...]] = (
    "_SECRET",
    "_SECRET_KEY",
    "_TOKEN",
    "_API_KEY",
    "_PASSWORD",
    "_PRIVATE_KEY",
    "_ACCESS_KEY",
    "_CREDENTIAL",
    "_CREDENTIALS",
)


def _as_dict(value: Any) -> dict[str, Any]:
    """将动态 JSON 值安全窄化为 `dict[str, Any]`；非字典时返回空字典。"""
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    """将动态 JSON 值安全窄化为 `list[Any]`；非列表时返回空列表。"""
    return cast(list[Any], value) if isinstance(value, list) else []


def _as_str(value: Any) -> str | None:
    """若值为字符串则返回自身，否则返回 `None`。"""
    return value if isinstance(value, str) else None


def _strip_optional(value: str | None) -> str | None:
    """去除可选字符串首尾空白；若为空白或 `None` 则统一返回 `None`。"""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _as_int(value: Any, default: int = 0) -> int:
    """安全将动态 JSON 值转换为整数，失败时回退到 `default`。"""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, (float, str)):
        try:
            return int(value)
        except ValueError:
            return default
    return default


def _as_float(value: Any, default: float = 0.0) -> float:
    """安全将动态 JSON 值转换为浮点数，失败时回退到 `default`。"""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _resolve_timeout(explicit: float | None, fallback: float) -> float:
    """解析任务超时秒数（下限 10 秒），优先级：显式参数 > `CODEX_DEFAULT_TIMEOUT_SEC` > 默认回退值。"""
    if explicit is not None:
        return max(10.0, float(explicit))
    raw = os.environ.get("CODEX_DEFAULT_TIMEOUT_SEC", "").strip()
    if raw:
        try:
            parsed = float(raw)
            if parsed >= 10.0:
                return parsed
        except ValueError:
            pass
    return fallback


def _normalize_sandbox(value: Any) -> str | None:
    """将各种写法的沙箱模式（如 `readOnly`、`workspace_write`）统一为标准短横线命名。"""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower().replace("_", "-")
    if cleaned in {"read-only", "readonly"}:
        return "read-only"
    if cleaned in {"workspace-write", "workspacewrite"}:
        return "workspace-write"
    if cleaned in {"danger-full-access", "dangerfullaccess"}:
        return "danger-full-access"
    return cleaned or None


def _norm_path_for_cmp(path_str: str) -> str:
    """将路径展开并归一化，用于跨平台（含 Windows 大小写不敏感）路径等价比较。"""
    try:
        resolved = str(Path(path_str).expanduser().resolve())
    except OSError:
        resolved = os.path.abspath(path_str)
    return os.path.normcase(resolved) if sys.platform == "win32" else resolved


# 需要剥离的外层 Python/uv 包装环境变量，避免干扰 Codex 子进程执行的项目命令
_WRAPPER_ENV_KEYS: Final[frozenset[str]] = frozenset(
    {
        "PYTHONSAFEPATH",
        "UV_RUN_RECURSION_DEPTH",
        "VIRTUAL_ENV",
    }
)
# 当前 MCP 包所在的 `src/` 目录，用于从子进程 PYTHONPATH 中剔除自身路径
_PACKAGE_SRC_DIR: Final[str] = _norm_path_for_cmp(str(Path(__file__).resolve().parents[1]))


def _sanitize_pythonpath(value: str) -> str | None:
    """从 `PYTHONPATH` 中移除本 MCP 服务自身的 `src/` 目录，避免污染子进程 Python 环境。"""
    kept: list[str] = []
    for entry in value.split(os.pathsep):
        cleaned = entry.strip()
        if not cleaned:
            continue
        if _norm_path_for_cmp(cleaned) == _PACKAGE_SRC_DIR:
            continue
        kept.append(cleaned)
    return os.pathsep.join(kept) if kept else None


def _is_secret_env_key(key: str, *, allow_api_key: bool) -> bool:
    """判断环境变量名是否属于需要向 Codex 子进程屏蔽的敏感凭据键。"""
    upper = key.upper()
    if upper in {"OPENAI_API_KEY", "CODEX_API_KEY"}:
        return not allow_api_key
    if upper in _SAFE_ENV_ALLOWLIST:
        return False
    if upper.startswith("AWS_") or upper in _EXACT_SECRET_ENV_KEYS:
        return True
    return upper.endswith(_SECRET_ENV_SUFFIXES)


def _allowed_roots_from_env() -> list[Path] | None:
    """解析 `CODEX_ALLOWED_ROOTS` 允许工作目录根列表；未配置返回 `None`，无效或不存在目录时直接报错。"""
    raw_env = os.environ.get("CODEX_ALLOWED_ROOTS")
    if raw_env is None or raw_env == "":
        return None
    roots: list[Path] = []
    for part in raw_env.split(os.pathsep):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            resolved = Path(cleaned).expanduser().resolve()
        except OSError as exc:
            raise ValueError(f"Invalid entry in CODEX_ALLOWED_ROOTS '{cleaned}': {exc}") from exc
        if not safe_is_dir(resolved):
            raise ValueError(f"Entry in CODEX_ALLOWED_ROOTS is not an existing directory: '{cleaned}'")
        roots.append(resolved)
    if not roots:
        raise ValueError("CODEX_ALLOWED_ROOTS is set but contains no valid root directories.")
    return roots


def _dir_identity(path: Path) -> tuple[int, int] | None:
    """读取目录的 `(st_dev, st_ino)` 身份标识，用于检测锁等待期间的目录替换（TOCTOU）。"""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino) if info.st_ino != 0 else None


def _normalize_and_validate_cwd(cwd: str) -> str:
    """解析并校验目标工作目录存在且位于 `CODEX_ALLOWED_ROOTS` 允许范围内。"""
    try:
        resolved = Path(cwd).expanduser().resolve()
    except OSError as exc:
        raise ValueError(f"Invalid working directory '{cwd}': {exc}") from exc
    if not safe_is_dir(resolved):
        raise ValueError(f"Working directory does not exist: {cwd}")

    allowed_roots = _allowed_roots_from_env()
    if allowed_roots is not None:
        for root in allowed_roots:
            try:
                if resolved.is_relative_to(root):
                    break
            except ValueError:
                continue
        else:
            raise ValueError(f"Working directory '{resolved}' is outside CODEX_ALLOWED_ROOTS.")

    return str(resolved)


def _revalidate_cwd_identity(
    expected_cwd: str,
    expected_identity: tuple[int, int] | None = None,
    *,
    check_allowed_roots: bool = True,
) -> str:
    """在实际使用前重新解析并核验工作目录归属与目录身份，不重复解析预期目标路径以防掩盖替换。"""
    if check_allowed_roots:
        revalidated = _normalize_and_validate_cwd(expected_cwd)
    else:
        try:
            resolved = Path(expected_cwd).expanduser().resolve()
        except OSError as exc:
            raise ValueError(f"Invalid working directory '{expected_cwd}': {exc}") from exc
        if not safe_is_dir(resolved):
            raise ValueError(f"Working directory does not exist: {expected_cwd}")
        revalidated = str(resolved)
    revalidated_cmp = os.path.normcase(revalidated) if sys.platform == "win32" else revalidated
    expected_cmp = os.path.normcase(expected_cwd) if sys.platform == "win32" else expected_cwd
    if revalidated_cmp != expected_cmp:
        raise ValueError(f"Working directory '{expected_cwd}' changed target path before execution.")
    if expected_identity is not None:
        current_identity = _dir_identity(Path(revalidated))
        if current_identity != expected_identity:
            raise ValueError(f"Working directory '{expected_cwd}' changed directory identity before execution.")
    return revalidated


def _build_turn_sandbox_policy(
    sandbox: str,
    cwd: str,
    effective_policy: Any = None,
) -> dict[str, Any]:
    """为 `turn/start` 构造与本次请求严格匹配的显式 `sandboxPolicy`，并保留原线程更严格的限制字段。"""
    norm = _normalize_sandbox(sandbox) or sandbox
    src_policy = cast(dict[str, Any], effective_policy) if isinstance(effective_policy, dict) else {}
    if norm == "read-only":
        policy: dict[str, Any] = {"type": "readOnly"}
        if isinstance(src_policy.get("access"), dict):
            policy["access"] = dict(cast(dict[str, Any], src_policy["access"]))
        return policy
    if norm == "workspace-write":
        policy = {
            "type": "workspaceWrite",
            "writableRoots": [cwd],
            "networkAccess": False,
        }
        if src_policy.get("excludeTmpdirEnvVar") is True:
            policy["excludeTmpdirEnvVar"] = True
        if src_policy.get("excludeSlashTmp") is True:
            policy["excludeSlashTmp"] = True
        if isinstance(src_policy.get("readOnlyAccess"), dict):
            policy["readOnlyAccess"] = dict(cast(dict[str, Any], src_policy["readOnlyAccess"]))
        return policy
    raise ValueError(f"Unsupported sandbox mode: {sandbox!r}")


def _paths_overlap(a: Path, b: Path) -> bool:
    """判断两个目录路径是否相同或存在父子包含关系，用于重叠可写工作区互斥。"""
    a_cmp = Path(_norm_path_for_cmp(str(a)))
    b_cmp = Path(_norm_path_for_cmp(str(b)))
    return a_cmp == b_cmp or a_cmp.is_relative_to(b_cmp) or b_cmp.is_relative_to(a_cmp)


class _PendingRequest:
    """等待 JSON-RPC 响应的单次请求同步句柄。"""

    def __init__(self) -> None:
        self.event: threading.Event = threading.Event()
        self.response: dict[str, Any] | None = None


class CodexAppServerClient:
    """线程安全的官方 `codex app-server --stdio` 长连接客户端封装。"""

    def __init__(self, codex_exe: str | None = None, *, data_dir: Path | str | None = None) -> None:
        """初始化客户端状态、线程锁、遥测存储与配额磁盘缓存，并注册退出清理钩子。"""
        self._explicit_exe: str | None = codex_exe
        self._resolved_exe: str | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._proc_gen: int = 0
        # 已确认退出或 reset 回收的最高进程代次水位线，防止迟到的旧 worker 重新锁住工作区
        self._exited_proc_gen: int = -1
        self._proc_job_handle: int | None = None
        self._closed: bool = False
        # _lifecycle_lock 保护子进程启停；_write_lock 串行化 stdin 写入；_state_lock 保护内存状态表
        self._lifecycle_lock: threading.Lock = threading.Lock()
        self._write_lock: threading.Lock = threading.Lock()
        self._state_lock: threading.Lock = threading.Lock()
        self._write_cond: threading.Condition = threading.Condition(self._state_lock)
        self._next_id: int = 1
        self._pending: dict[int, _PendingRequest] = {}
        self._thread_queues: dict[str, Queue[dict[str, Any] | None]] = {}
        self._threads: dict[str, dict[str, Any]] = {}
        self._thread_locks: dict[str, threading.Lock] = {}
        self._thread_lock_users: dict[str, int] = {}
        # 同一或重叠工作区仅允许一个 workspace-write 任务并发写入，避免文件竞争与 Git 快照串味
        self._cwd_write_locks: dict[str, Path] = {}
        # 终态未知的远端轮次记录（带进程代次）：确认匹配完成或进程树退出前禁止复用线程或并发写重叠目录
        self._unsettled_threads: dict[str, tuple[int, str | None]] = {}
        self._unsettled_write_paths: dict[str, tuple[int, Path]] = {}
        # 由读取线程在状态锁内按单调序号登记近期已完成轮次，确保复用线程时旧轮次不会误判为本轮完成
        self._completed_seq: int = 0
        self._completed_turns: deque[tuple[int, int, str, str | None]] = deque(maxlen=64)
        self._stderr_tail: deque[str] = deque(maxlen=60)
        self._stderr_thread: threading.Thread | None = None
        self._reader_thread: threading.Thread | None = None
        self._jobs: dict[str, dict[str, Any]] = {}
        self._user_agent: str | None = None
        self._account: dict[str, Any] = {}
        self._ask_cwd: str | None = None
        self._quota_cache: tuple[float, dict[str, Any]] | None = None
        self._quota_refreshing: bool = False
        self.telemetry: TelemetryStore = TelemetryStore(data_dir=data_dir)
        self._quota_cache_path: Path = self.telemetry.data_dir / "codex-mcp-quota-cache.json"
        self._load_quota_disk_cache()
        atexit.register(self.shutdown)

    @property
    def codex_exe(self) -> str:
        """惰性解析并缓存可用的本机 Codex 可执行文件路径。"""
        if not self._resolved_exe or not safe_is_file(self._resolved_exe):
            self._resolved_exe = find_codex_exe(self._explicit_exe)
        return self._resolved_exe

    def _get_ask_cwd(self) -> str:
        """为未指定 `cwd` 的只读问答分配一个独立的空临时目录，避免意外读取当前工作区。"""
        if self._ask_cwd and safe_is_dir(self._ask_cwd):
            return self._ask_cwd
        self._ask_cwd = str(Path(tempfile.mkdtemp(prefix="codex-mcp-ask-")).resolve())
        return self._ask_cwd

    def _allow_api_key(self) -> bool:
        """判断是否显式开启了 `CODEX_ALLOW_API_KEY` 以允许 API Key 计费模式。"""
        return os.environ.get("CODEX_ALLOW_API_KEY", "").strip().lower() in {"1", "true", "yes"}

    def _build_env(self) -> dict[str, str]:
        """构造传给 Codex 子进程的最小安全环境变量表，剥离敏感凭据与外层虚拟环境污染。"""
        allow_api_key = self._allow_api_key()
        env: dict[str, str] = {}
        for key, value in os.environ.items():
            upper = key.upper()
            if upper in _WRAPPER_ENV_KEYS or _is_secret_env_key(key, allow_api_key=allow_api_key):
                continue
            if upper == "PYTHONPATH":
                cleaned = _sanitize_pythonpath(value)
                if cleaned is None:
                    continue
                env[key] = cleaned
                continue
            env[key] = value
        return env

    def _send_json(self, payload: dict[str, Any]) -> None:
        """向 `codex app-server` 的标准输入写入一行 JSON-RPC 消息。"""
        line = json.dumps(payload, ensure_ascii=True)
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                raise self._app_server_error("Codex app-server process is not running.")
            try:
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                raise self._app_server_error("Codex app-server connection closed while writing.") from exc

    def _app_server_error(self, message: str, stderr_tail: deque[str] | None = None) -> RuntimeError:
        """构造包含近期 stderr 尾部日志的 `RuntimeError`，便于排查子进程异常退出。"""
        with self._state_lock:
            tail = "\n".join(self._stderr_tail if stderr_tail is None else stderr_tail)
        if tail:
            message += f"\nCodex app-server stderr:\n{tail}"
        return RuntimeError(message)

    def _read_stderr(self, proc: subprocess.Popen[str], tail: deque[str]) -> None:
        """后台守护线程：持续消费子进程 stderr 并保留最近 60 行日志。"""
        assert proc.stderr is not None
        with proc.stderr:
            for line in proc.stderr:
                with self._state_lock:
                    tail.append(line.rstrip())

    def _reader_loop(
        self,
        proc: subprocess.Popen[str],
        stderr_thread: threading.Thread,
        proc_gen: int | None = None,
    ) -> None:
        """后台读取线程：解析子进程 stdout 上的 JSON-RPC 响应与通知，并按 `threadId` 路由。"""
        effective_gen = self._proc_gen if proc_gen is None else proc_gen
        try:
            assert proc.stdout is not None
            while True:
                try:
                    raw_line = proc.stdout.readline(MAX_RPC_LINE_BYTES + 1)
                except (OSError, ValueError):
                    break
                if not raw_line:
                    break
                if len(raw_line) > MAX_RPC_LINE_BYTES and not raw_line.endswith("\n"):
                    # 丢弃超长异常帧，防止无界内存缓冲导致 OOM
                    try:
                        while True:
                            chunk = proc.stdout.readline(65536)
                            if not chunk or chunk.endswith("\n"):
                                break
                    except (OSError, ValueError):
                        break
                    continue
                if self._proc is not proc:
                    break
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    decoded: Any = json.loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(decoded, dict):
                    continue
                event = cast(dict[str, Any], decoded)

                # 明确拒绝服务端反向发起的 RPC 请求（客户端不开放服务端回调工具）
                if "method" in event and "id" in event:
                    try:
                        self._send_json(
                            {
                                "id": event["id"],
                                "error": {
                                    "code": -32601,
                                    "message": "Server requests are disabled.",
                                },
                            }
                        )
                    except RuntimeError:
                        break
                    continue

                # 匹配客户端主动发出的请求响应并唤醒等待线程
                if "id" in event and "method" not in event:
                    req_id = event["id"]
                    if isinstance(req_id, int):
                        with self._state_lock:
                            pending = self._pending.get(req_id)
                        if pending is not None:
                            pending.response = event
                            pending.event.set()
                    continue

                # 将流式通知事件路由到对应 thread 的阻塞队列，并在同一状态锁下登记终态以消除竞态
                params = _as_dict(event.get("params"))
                thread_id = _as_str(params.get("threadId"))
                if thread_id:
                    with self._state_lock:
                        if event.get("method") == "turn/completed":
                            completed_tid = _as_str(_as_dict(params.get("turn")).get("id"))
                            self._completed_seq += 1
                            self._completed_turns.append((self._completed_seq, effective_gen, thread_id, completed_tid))
                            if thread_id in self._unsettled_threads:
                                expected_gen, expected_tid = self._unsettled_threads[thread_id]
                                turn_matched = expected_tid is None or (
                                    completed_tid is not None and completed_tid == expected_tid
                                )
                                if expected_gen == effective_gen and turn_matched:
                                    self._unsettled_threads.pop(thread_id, None)
                                    self._unsettled_write_paths.pop(thread_id, None)
                                    self._write_cond.notify_all()
                        queue = self._thread_queues.get(thread_id)
                    if queue is not None:
                        queue.put(event)
        finally:
            stderr_thread.join(timeout=0.5)
            # 由读取线程自身负责在退出后关闭 stdout，避免其他线程关闭 TextIOWrapper 时发生锁死
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except (OSError, ValueError):
                    pass
            proc_exited = proc.poll() is not None
            with self._state_lock:
                if self._proc is proc:
                    self._notify_disconnected_locked(proc_exited=proc_exited, proc_gen=effective_gen)

    def _notify_disconnected_locked(self, *, proc_exited: bool = False, proc_gen: int | None = None) -> None:
        """在持有状态锁时通知等待调用连接已断开；仅在确认子进程已退出时清除该代次的终态未知标记。"""
        for pending in self._pending.values():
            pending.event.set()
        for queue in self._thread_queues.values():
            queue.put(None)
        if proc_exited:
            exited_gen = self._proc_gen if proc_gen is None else proc_gen
            self._exited_proc_gen = max(self._exited_proc_gen, exited_gen)
            if proc_gen is None:
                self._unsettled_threads.clear()
                self._unsettled_write_paths.clear()
            else:
                for tid in [k for k, (gen, _) in self._unsettled_threads.items() if gen <= exited_gen]:
                    self._unsettled_threads.pop(tid, None)
                for tid in [k for k, (gen, _) in self._unsettled_write_paths.items() if gen <= exited_gen]:
                    self._unsettled_write_paths.pop(tid, None)
            self._write_cond.notify_all()

    def _request(self, method: str, params: dict[str, Any], timeout_sec: float = 30.0) -> dict[str, Any]:
        """向 `codex app-server` 发送同步 JSON-RPC 请求并等待结果或超时。"""
        with self._state_lock:
            req_id = self._next_id
            self._next_id += 1
            pending = _PendingRequest()
            self._pending[req_id] = pending
            stderr_tail = self._stderr_tail

        try:
            self._send_json({"id": req_id, "method": method, "params": params})
            if not pending.event.wait(timeout=timeout_sec):
                raise RuntimeError(f"Codex {method} timed out after {timeout_sec:.0f}s.")
            if pending.response is None:
                raise self._app_server_error(f"Codex app-server closed while waiting for {method}.", stderr_tail)
            if "error" in pending.response:
                err_raw = pending.response["error"]
                err_msg = _as_dict(err_raw).get("message", err_raw) if isinstance(err_raw, dict) else err_raw
                raise RuntimeError(f"Codex {method} failed: {err_msg}")
            return _as_dict(pending.response.get("result"))
        finally:
            with self._state_lock:
                self._pending.pop(req_id, None)

    def ensure_started(self) -> None:
        """确保 `codex app-server` 子进程已启动且处于存活状态；永久关闭后禁止重启。"""
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("CodexAppServerClient has been shut down.")
            if self._proc is not None and self._proc.poll() is None:
                return
            self._start_locked()

    def _start_locked(self) -> None:
        """在持有生命周期锁时拉起 `codex app-server --stdio` 并完成握手与账号鉴权校验。"""
        if self._closed:
            raise RuntimeError("CodexAppServerClient has been shut down.")
        self._terminate_proc_locked()
        with self._state_lock:
            self._clear_threads_locked()
            self._thread_queues.clear()
            self._stderr_tail = deque(maxlen=60)
        self._user_agent = None
        self._account = {}
        exe = self.codex_exe
        cmd = [*resolve_launch_command(exe), "app-server", "--stdio"]
        env = self._build_env()
        proc_cwd = str(safe_home())
        if not safe_is_dir(proc_cwd):
            proc_cwd = tempfile.gettempdir()
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=proc_cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                **popen_kwargs(),
            )
        except OSError as exc:
            raise self._app_server_error(f"Could not start Codex app-server: {exc}") from exc
        with self._state_lock:
            self._proc = proc
            self._proc_gen += 1
            proc_gen = self._proc_gen
            self._proc_job_handle = assign_process_to_kill_job(proc)
        stderr_thread = threading.Thread(target=self._read_stderr, args=(proc, self._stderr_tail), daemon=True)
        reader_thread = threading.Thread(target=self._reader_loop, args=(proc, stderr_thread, proc_gen), daemon=True)
        self._stderr_thread = stderr_thread
        self._reader_thread = reader_thread
        stderr_thread.start()
        reader_thread.start()

        try:
            init_res = self._request(
                "initialize",
                {"clientInfo": {"name": "codex_mcp", "version": __version__}},
                timeout_sec=20.0,
            )
            self._user_agent = _as_str(init_res.get("userAgent"))
            self._send_json({"method": "initialized"})

            # 默认强制要求官方 ChatGPT 登录态，防止意外消耗付费 API Key 余额
            acct_res = self._request("account/read", {"refreshToken": False}, timeout_sec=15.0)
            account = _as_dict(acct_res.get("account"))
            if not self._allow_api_key() and account.get("type") != "chatgpt":
                raise RuntimeError("Codex app-server did not report an active ChatGPT login. Run `codex login` first.")
            self._account = account
        except Exception as exc:
            self._terminate_proc_locked()
            message = str(exc).partition("\nCodex app-server stderr:\n")[0]
            raise self._app_server_error(message) from exc

    def _terminate_proc_locked(self) -> bool:
        """在持有生命周期锁时终止子进程树、唤醒阻塞调用并回收句柄；返回是否已确认进程退出。"""
        with self._state_lock:
            proc = self._proc
            proc_gen = self._proc_gen
            job_handle = self._proc_job_handle
            reader_thread = self._reader_thread
            stderr_thread = self._stderr_thread
            self._proc_job_handle = None
        if proc is None:
            close_process_job(job_handle)
            return True
        try:
            close_process_job(job_handle)
            terminate_process_tree(proc, timeout=5.0)
        finally:
            if reader_thread is not None:
                reader_thread.join(timeout=1.0)
            if stderr_thread is not None:
                stderr_thread.join(timeout=0.5)
            proc_exited = proc.poll() is not None
            with self._state_lock:
                if proc_exited:
                    if self._proc is proc:
                        self._proc = None
                    if self._reader_thread is reader_thread:
                        self._reader_thread = None
                    if self._stderr_thread is stderr_thread:
                        self._stderr_thread = None
                self._notify_disconnected_locked(proc_exited=proc_exited, proc_gen=proc_gen)
            # stdin 的有界关闭已统一由 terminate_process_tree 负责；
            # 仅当读取线程已彻底退出时才补充关闭 stdout，避免跨线程 close() 死锁 _lifecycle_lock
            if proc.stdout is not None and (reader_thread is None or not reader_thread.is_alive()):
                try:
                    proc.stdout.close()
                except (OSError, ValueError):
                    pass
        return proc_exited

    def shutdown(self) -> None:
        """永久关闭客户端：禁止重启子进程、通知全部后台任务取消并回收子进程与临时目录。"""
        with self._state_lock:
            self._closed = True
            for job in self._jobs.values():
                if job.get("status") in _ACTIVE_JOB_STATUSES:
                    job["status"] = "cancelling"
                    cancel_ev = job.get("_cancel_event")
                    if isinstance(cancel_ev, threading.Event):
                        cancel_ev.set()
            self._write_cond.notify_all()
        with self._lifecycle_lock:
            self._terminate_proc_locked()
            with self._state_lock:
                self._clear_threads_locked()
        if self._ask_cwd and safe_is_dir(self._ask_cwd):
            shutil.rmtree(self._ask_cwd, ignore_errors=True)
            self._ask_cwd = None

    def list_models(self) -> dict[str, Any]:
        """分页查询当前账号可用的官方模型列表，并与本地缓存元数据合并返回。"""
        self.ensure_started()
        defaults = read_codex_defaults()
        cached: dict[str, CachedModelMetadata] = defaults["cached_models"]

        raw_entries: list[Any] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        models_truncated = False
        max_pages = 100
        for page_idx in range(max_pages):
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            live = self._request("model/list", params, timeout_sec=15.0)
            raw_entries.extend(_as_list(live.get("data")))
            next_cursor = _as_str(live.get("nextCursor"))
            if not next_cursor:
                break
            if next_cursor in seen_cursors or page_idx + 1 >= max_pages:
                models_truncated = True
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        models: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw_entry in raw_entries:
            entry = _as_dict(raw_entry)
            model_id = _as_str(entry.get("id")) or _as_str(entry.get("model"))
            if not model_id or model_id in seen_ids:
                continue
            seen_ids.add(model_id)
            cache_meta = cached.get(model_id)
            has_live_levels = isinstance(entry.get("supportedReasoningEfforts"), list)
            live_supported: list[str] = []
            for raw_lvl in _as_list(entry.get("supportedReasoningEfforts")):
                if isinstance(raw_lvl, str):
                    effort: str | None = raw_lvl
                else:
                    lvl_dict = _as_dict(raw_lvl)
                    effort = _as_str(lvl_dict.get("reasoningEffort")) or _as_str(lvl_dict.get("effort"))
                if effort:
                    live_supported.append(effort)
            # 服务端显式返回列表（含空列表）时以实时结果为准，仅在字段缺失时回退本地缓存
            supported: list[str] = (
                live_supported
                if has_live_levels
                else (list(cache_meta["supported_reasoning_levels"]) if cache_meta else [])
            )

            models.append(
                {
                    "id": model_id,
                    "display_name": (
                        _as_str(entry.get("displayName"))
                        or (cache_meta["display_name"] if cache_meta else None)
                        or model_id
                    ),
                    "description": (
                        _as_str(entry.get("description")) or (cache_meta["description"] if cache_meta else None) or ""
                    ),
                    "default_reasoning_effort": (
                        _as_str(entry.get("defaultReasoningEffort"))
                        or (cache_meta["default_reasoning_level"] if cache_meta else None)
                    ),
                    "supported_reasoning_efforts": supported,
                    "is_cli_default": bool(entry.get("isDefault")),
                    "is_configured_default": model_id == defaults["default_model"],
                }
            )

        result: dict[str, Any] = {
            "codex_exe": self.codex_exe,
            "user_agent": self._user_agent,
            "account": {
                "type": self._account.get("type"),
                "plan_type": self._account.get("planType"),
            },
            "configured_default_model": defaults["default_model"],
            "configured_default_reasoning_effort": defaults["default_reasoning_effort"],
            "models": models,
        }
        if models_truncated:
            result["models_truncated"] = True
        return result

    def run_doctor(self) -> dict[str, Any]:
        """执行端到端环境自检（Python 版本、UI 资源包、Codex 可执行文件、登录态与模型列表）。"""
        defaults = read_codex_defaults()
        allow_api_key = self._allow_api_key()
        bundles = inspect_ui_bundles()
        report: dict[str, Any] = {
            "ok": False,
            "server_version": __version__,
            "python_version": sys.version.split()[0],
            "protocol": "codex app-server --stdio",
            "official_binary": True,
            "external_proxy": False,
            "telemetry_storage": "local_jsonl",
            "data_dir": str(self.telemetry.data_dir),
            "auth_mode": "api_key" if allow_api_key else "chatgpt_official",
            "codex_exe": None,
            "user_agent": None,
            "account": {},
            "configured_default_model": defaults["default_model"],
            "configured_default_reasoning_effort": defaults["default_reasoning_effort"],
            "model_count": 0,
            "ui_bundles": bundles,
        }
        errors: list[str] = []
        py_ver = (sys.version_info.major, sys.version_info.minor)
        if py_ver < (3, 11):
            errors.append("Python 3.11 or newer is required.")

        for name, info in bundles.items():
            if not info["exists"] or not info["size_bytes"] or not info.get("valid", True):
                errors.append(info.get("error") or f"UI bundle '{name}' is missing or invalid: {info['path']}")

        try:
            report["codex_exe"] = self.codex_exe
            self.ensure_started()
            models = self.list_models()
            for key in ("user_agent", "account", "configured_default_model", "configured_default_reasoning_effort"):
                report[key] = models[key]
            report["model_count"] = len(_as_list(models.get("models")))
            acct_type = _as_dict(report.get("account")).get("type")
            if acct_type == "chatgpt":
                report["auth_mode"] = "chatgpt_official"
            elif allow_api_key:
                report["auth_mode"] = "api_key"
        except (OSError, RuntimeError) as exc:
            errors.append(str(exc))

        report["ok"] = not errors
        if errors:
            report["errors"] = errors
        return report

    @contextmanager
    def _cwd_write_lock(
        self,
        cwd: str | None,
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Generator[None, None, None]:
        """按重叠目录对 `workspace-write` 互斥（含父子目录与终态未知保护，锁序恒在 `_thread_turn_lock` 之前）。"""
        if not cwd:
            yield
            return
        key = _norm_path_for_cmp(cwd)
        target_path = Path(cwd).expanduser().resolve()
        with self._write_cond:
            while any(_paths_overlap(target_path, held) for held in self._cwd_write_locks.values()):
                if self._closed:
                    raise RuntimeError("CodexAppServerClient has been shut down.")
                if cancel_check and cancel_check():
                    raise RuntimeError("Task was cancelled while waiting for workspace lock.")
                self._write_cond.wait(timeout=0.25 if cancel_check else 1.0)
            if self._closed:
                raise RuntimeError("CodexAppServerClient has been shut down.")
            if cancel_check and cancel_check():
                raise RuntimeError("Task was cancelled while waiting for workspace lock.")
            for u_tid, (_, u_path) in self._unsettled_write_paths.items():
                if _paths_overlap(target_path, u_path):
                    raise RuntimeError(
                        f"Workspace '{target_path}' has an unsettled remote turn on thread '{u_tid}'. "
                        "Wait for it to finish or call codex_manage_threads(action='reset') to recover."
                    )
            self._cwd_write_locks[key] = target_path
        try:
            yield
        finally:
            with self._write_cond:
                self._cwd_write_locks.pop(key, None)
                self._write_cond.notify_all()

    @contextmanager
    def _thread_turn_lock(self, thread_id: str | None) -> Generator[None, None, None]:
        """按 `thread_id` 提供串行化互斥锁，避免同一 Codex 会话并发运行多个 turn 导致状态错乱。"""
        if not thread_id:
            yield
            return
        with self._state_lock:
            lock = self._thread_locks.get(thread_id)
            if lock is None:
                lock = self._thread_locks[thread_id] = threading.Lock()
            self._thread_lock_users[thread_id] = self._thread_lock_users.get(thread_id, 0) + 1
        try:
            with lock:
                yield
        finally:
            with self._state_lock:
                self._thread_lock_users[thread_id] -= 1
                if not self._thread_lock_users[thread_id]:
                    del self._thread_lock_users[thread_id]
                    if thread_id not in self._threads:
                        self._thread_locks.pop(thread_id, None)

    def _clear_threads_locked(self) -> None:
        """在持有状态锁时清空会话元数据，并回收当前无等待者的线程锁。"""
        self._threads.clear()
        for thread_id in self._thread_locks.keys() - self._thread_lock_users.keys():
            del self._thread_locks[thread_id]

    @staticmethod
    def _validate_thread_binding(
        *,
        thread_id: str,
        recorded_sandbox: Any,
        recorded_cwd: str | None,
        requested_sandbox: str,
        requested_cwd: str,
        action: str = "resume",
        require_policy_dict: bool = False,
    ) -> str:
        """校验新建或复用会话时的有效沙箱策略与工作目录（含额外可写根与网络授权），防止静默放宽权限。"""
        norm_requested_sandbox = _normalize_sandbox(requested_sandbox)
        if isinstance(recorded_sandbox, dict):
            sb_dict = cast(dict[str, Any], recorded_sandbox)
            norm_recorded_sandbox = _normalize_sandbox(sb_dict.get("type"))
        else:
            sb_dict = None
            if require_policy_dict:
                raise ValueError(
                    f"Cannot {action} thread '{thread_id}': sandbox policy object is required for verification."
                )
            norm_recorded_sandbox = _normalize_sandbox(recorded_sandbox)

        if norm_recorded_sandbox is None or norm_recorded_sandbox != norm_requested_sandbox:
            raise ValueError(
                f"Cannot {action} thread '{thread_id}': sandbox mismatch "
                f"(thread={norm_recorded_sandbox!r}, requested={norm_requested_sandbox!r})."
            )
        if not recorded_cwd or _norm_path_for_cmp(recorded_cwd) != _norm_path_for_cmp(requested_cwd):
            raise ValueError(
                f"Cannot {action} thread '{thread_id}': cwd mismatch "
                f"(thread={recorded_cwd!r}, requested={requested_cwd!r})."
            )

        if sb_dict is not None:
            if sb_dict.get("networkAccess") or sb_dict.get("network_access"):
                raise ValueError(
                    f"Cannot {action} thread '{thread_id}': sandbox policy mismatch (networkAccess enabled)."
                )
            raw_roots = sb_dict.get("writableRoots") if "writableRoots" in sb_dict else sb_dict.get("writable_roots")
            if raw_roots is not None:
                if not isinstance(raw_roots, list):
                    raise ValueError(
                        f"Cannot {action} thread '{thread_id}': sandbox policy mismatch (invalid writableRoots)."
                    )
                roots_list = cast(list[Any], raw_roots)
                if norm_requested_sandbox == "read-only" and roots_list:
                    raise ValueError(
                        f"Cannot {action} thread '{thread_id}': sandbox policy mismatch "
                        "(read-only thread grants writableRoots)."
                    )
                if norm_requested_sandbox == "workspace-write":
                    req_cwd_path = Path(requested_cwd).expanduser().resolve()
                    for entry in roots_list:
                        if not isinstance(entry, str) or not entry.strip():
                            raise ValueError(
                                f"Cannot {action} thread '{thread_id}': "
                                "sandbox policy mismatch (invalid writable root)."
                            )
                        try:
                            root_path = Path(entry).expanduser().resolve()
                        except OSError as exc:
                            raise ValueError(
                                f"Cannot {action} thread '{thread_id}': sandbox policy mismatch ({exc})."
                            ) from exc
                        if not root_path.is_relative_to(req_cwd_path):
                            raise ValueError(
                                f"Cannot {action} thread '{thread_id}': sandbox policy mismatch "
                                f"(writable root '{root_path}' is outside requested cwd '{req_cwd_path}')."
                            )

        return norm_recorded_sandbox

    def _start_or_resume_thread(
        self,
        *,
        cwd: str,
        sandbox: str,
        model: str | None,
        reasoning_effort: str | None,
        thread_id: str | None,
    ) -> tuple[str, dict[str, Any]]:
        """新建或恢复 Codex 会话线程，并共用统一有效策略校验确保权限不宽于调用方请求。"""
        norm_sandbox = _normalize_sandbox(sandbox) or sandbox
        if thread_id:
            with self._state_lock:
                tracked = self._threads.get(thread_id)
            if tracked is not None:
                self._validate_thread_binding(
                    thread_id=thread_id,
                    recorded_sandbox=tracked.get("sandbox_policy", tracked.get("sandbox")),
                    recorded_cwd=_as_str(tracked.get("cwd")),
                    requested_sandbox=norm_sandbox,
                    requested_cwd=cwd,
                    action="resume",
                )
                return thread_id, dict(tracked)

            try:
                resumed = self._request("thread/resume", {"threadId": thread_id}, timeout_sec=15.0)
            except RuntimeError as exc:
                raise RuntimeError(f"Thread '{thread_id}' is not active or could not be resumed: {exc}") from exc

            raw_sb = resumed.get("sandbox")
            resumed_cwd = _as_str(resumed.get("cwd"))
            resumed_sandbox = self._validate_thread_binding(
                thread_id=thread_id,
                recorded_sandbox=raw_sb,
                recorded_cwd=resumed_cwd,
                requested_sandbox=norm_sandbox,
                requested_cwd=cwd,
                action="resume",
                require_policy_dict=True,
            )

            meta: dict[str, Any] = {
                "thread_id": thread_id,
                "model": _as_str(resumed.get("model")),
                "reasoning_effort": _as_str(resumed.get("reasoningEffort")),
                "model_provider": _as_str(resumed.get("modelProvider")),
                "sandbox": resumed_sandbox,
                "sandbox_policy": raw_sb,
                "cwd": str(Path(resumed_cwd).expanduser().resolve()) if resumed_cwd else cwd,
                "created_at": time.time(),
                "last_used": time.time(),
                "turn_count": 0,
            }
            with self._state_lock:
                self._threads[thread_id] = meta
            return thread_id, dict(meta)

        params: dict[str, Any] = {
            "cwd": cwd,
            "sandbox": norm_sandbox,
            "approvalPolicy": "never",
            "ephemeral": False,
        }
        if model:
            params["model"] = model
        if reasoning_effort:
            params["config"] = {"model_reasoning_effort": reasoning_effort}

        started = self._request("thread/start", params, timeout_sec=20.0)
        new_tid = _as_str(_as_dict(started.get("thread")).get("id"))
        if not new_tid:
            raise RuntimeError("Codex thread/start did not return a thread id.")

        raw_sb = started.get("sandbox")
        started_cwd = _as_str(started.get("cwd"))
        try:
            started_sandbox = self._validate_thread_binding(
                thread_id=new_tid,
                recorded_sandbox=raw_sb,
                recorded_cwd=started_cwd,
                requested_sandbox=norm_sandbox,
                requested_cwd=cwd,
                action="start",
                require_policy_dict=True,
            )
        except Exception:
            # 策略校验失败时释放刚创建的远端线程订阅，避免持续泄露已加载线程
            try:
                self._request("thread/unsubscribe", {"threadId": new_tid}, timeout_sec=5.0)
            except RuntimeError:
                pass
            raise

        meta = {
            "thread_id": new_tid,
            "model": _as_str(started.get("model")),
            "reasoning_effort": _as_str(started.get("reasoningEffort")),
            "model_provider": _as_str(started.get("modelProvider")),
            "sandbox": started_sandbox,
            "sandbox_policy": raw_sb,
            "cwd": str(Path(started_cwd).expanduser().resolve()) if started_cwd else cwd,
            "created_at": time.time(),
            "last_used": time.time(),
            "turn_count": 0,
        }
        with self._state_lock:
            self._threads[new_tid] = meta
        return new_tid, dict(meta)

    def _execute_turn(
        self,
        *,
        prompt: str,
        cwd: str,
        sandbox: str,
        model: str | None = None,
        reasoning_effort: str | None = None,
        thread_id: str | None = None,
        timeout_sec: float = 180.0,
        progress_cb: ProgressCallback | None = None,
        milestone_cb: MilestoneCallback | None = None,
        cancel_check: Callable[[], bool] | None = None,
        cwd_identity: tuple[int, int] | None = None,
        check_allowed_roots: bool = True,
    ) -> dict[str, Any]:
        """准备会话线程并在线程级互斥锁保护下执行一次完整对话轮次（turn）。"""
        cwd = _revalidate_cwd_identity(cwd, cwd_identity, check_allowed_roots=check_allowed_roots)
        if cancel_check and cancel_check():
            raise RuntimeError("Task was cancelled before starting.")

        self.ensure_started()
        t0 = time.monotonic()
        tid, meta = self._start_or_resume_thread(
            cwd=cwd,
            sandbox=sandbox,
            model=model,
            reasoning_effort=reasoning_effort,
            thread_id=thread_id,
        )

        # 若调用方传入了已有 thread_id，外层已持有该线程锁；新建线程则在此处加锁
        with self._thread_turn_lock(tid if not thread_id else None):
            # 线程握手/恢复后、真正发起 turn/start 前再次复核目录归属与身份
            cwd = _revalidate_cwd_identity(cwd, cwd_identity, check_allowed_roots=check_allowed_roots)
            return self._run_turn(
                tid,
                meta,
                prompt,
                cwd,
                sandbox,
                model,
                reasoning_effort,
                timeout_sec,
                t0,
                progress_cb,
                milestone_cb,
                cancel_check=cancel_check,
            )

    def _run_turn(
        self,
        tid: str,
        meta: dict[str, Any],
        prompt: str,
        cwd: str,
        sandbox: str,
        model: str | None,
        reasoning_effort: str | None,
        timeout_sec: float,
        t0: float,
        progress_cb: ProgressCallback | None,
        milestone_cb: MilestoneCallback | None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """发起 `turn/start` 并消费流式事件，直到收到 `turn/completed`、超时或任务被取消。"""
        effective_model = model or _as_str(meta.get("model"))
        effective_effort = reasoning_effort or _as_str(meta.get("reasoning_effort"))

        event_queue: Queue[dict[str, Any] | None] = Queue()
        with self._state_lock:
            if tid in self._unsettled_threads:
                raise RuntimeError(
                    f"Thread '{tid}' has an unsettled remote turn whose termination could not be confirmed. "
                    "Call codex_manage_threads(action='reset') to recover."
                )
            self._thread_queues[tid] = event_queue
            stderr_tail = self._stderr_tail
            turn_proc_gen = self._proc_gen
            turn_start_seq = self._completed_seq

        turn_id: str | None = None
        token_usage: TokenUsage | None = None
        try:
            if progress_cb:
                progress_cb(tid, None, effective_model, effective_effort, "inProgress", "thread ready")
            if cancel_check and cancel_check():
                raise RuntimeError("Task was cancelled before turn start.")

            turn_params: dict[str, Any] = {
                "threadId": tid,
                "input": [{"type": "text", "text": prompt}],
                "cwd": cwd,
                "approvalPolicy": "never",
                "sandboxPolicy": _build_turn_sandbox_policy(sandbox, cwd, meta.get("sandbox_policy")),
            }
            if model:
                turn_params["model"] = model
            if reasoning_effort:
                turn_params["effort"] = reasoning_effort

            try:
                turn_res = self._request("turn/start", turn_params, timeout_sec=20.0)
            except RuntimeError as exc:
                err_lower = str(exc).lower()
                if "timed out" in err_lower or "closed while waiting" in err_lower:
                    self._mark_turn_unsettled(
                        tid,
                        None,
                        sandbox=sandbox,
                        cwd=cwd,
                        proc_gen=turn_proc_gen,
                        min_completed_seq=turn_start_seq,
                    )
                raise
            turn_id = _as_str(_as_dict(turn_res.get("turn")).get("id"))

            def settle() -> bool:
                return self._settle_aborted_turn(
                    tid,
                    turn_id,
                    event_queue,
                    sandbox=sandbox,
                    cwd=cwd,
                    proc_gen=turn_proc_gen,
                    min_completed_seq=turn_start_seq,
                )

            if progress_cb:
                progress_cb(tid, turn_id, effective_model, effective_effort, "inProgress", "running")
            if cancel_check and cancel_check():
                settle()
                raise RuntimeError("Task was cancelled.")

            final_messages: list[str] = []
            all_messages: list[str] = []
            # 同时实施“无进展空闲超时”与“总时长硬上限（至少 1 小时）”双层保护
            idle_timeout = max(10.0, float(timeout_sec))
            hard_cap = max(idle_timeout * 3.0, 3600.0)
            turn_started = time.monotonic()
            last_activity = turn_started
            last_step = "running"

            while True:
                if cancel_check and cancel_check():
                    settle()
                    raise RuntimeError("Task was cancelled.")

                now = time.monotonic()
                idle_remaining = (last_activity + idle_timeout) - now
                hard_remaining = (turn_started + hard_cap) - now
                remaining = min(idle_remaining, hard_remaining)
                if remaining <= 0:
                    settled = settle()
                    reason = (
                        f"Codex turn exceeded hard limit of {hard_cap:.0f}s"
                        if hard_remaining <= 0
                        else f"Codex turn timed out after {idle_timeout:.0f}s without progress"
                    )
                    suffix = "" if settled else " (remote turn state unknown; reset required before next write)"
                    raise RuntimeError(f"{reason} (thread_id={tid}, last_step={last_step}){suffix}.")

                # 支持取消的任务按 250ms 切片轮询取消标记，保持快速响应
                wait_slice = min(remaining, 0.25) if cancel_check else remaining
                try:
                    event = event_queue.get(timeout=wait_slice)
                except Empty:
                    if cancel_check and cancel_check():
                        settle()
                        raise RuntimeError("Task was cancelled.") from None
                    if cancel_check and wait_slice < remaining:
                        continue
                    settled = settle()
                    now = time.monotonic()
                    reason = (
                        f"Codex turn exceeded hard limit of {hard_cap:.0f}s"
                        if (turn_started + hard_cap) - now <= 0
                        else f"Codex turn timed out after {idle_timeout:.0f}s without progress"
                    )
                    suffix = "" if settled else " (remote turn state unknown; reset required before next write)"
                    raise RuntimeError(f"{reason} (thread_id={tid}, last_step={last_step}){suffix}.") from None

                if event is None:
                    # 收到断线信号但未能确认子进程已退出时，仍登记终态未知以阻止释放写锁后的并发写入
                    self._mark_turn_unsettled(
                        tid,
                        turn_id,
                        sandbox=sandbox,
                        cwd=cwd,
                        proc_gen=turn_proc_gen,
                        min_completed_seq=turn_start_seq,
                    )
                    raise self._app_server_error("Codex app-server connection closed during turn.", stderr_tail)

                method = _as_str(event.get("method"))
                params = _as_dict(event.get("params"))
                event_turn_id = _as_str(params.get("turnId")) or _as_str(_as_dict(params.get("turn")).get("id"))
                if turn_id and event_turn_id and event_turn_id != turn_id:
                    continue
                item = _as_dict(params.get("item"))

                if method in _PROGRESS_NOTIFICATION_METHODS or (method is not None and method.startswith("item/")):
                    last_activity = time.monotonic()

                if method == "thread/tokenUsage/updated":
                    tu = _as_dict(params.get("tokenUsage"))
                    raw_usage = tu.get("last") or tu.get("total")
                    normalized = (
                        normalize_token_usage(cast(Mapping[str, Any], raw_usage))
                        if isinstance(raw_usage, Mapping)
                        else None
                    )
                    if normalized is not None:
                        token_usage = normalized
                elif method in {"item/started", "item/completed"}:
                    kind = _as_str(item.get("type"))
                    if not kind:
                        continue
                    completed = method == "item/completed"
                    item_label = _ITEM_LABELS.get(kind, kind)
                    label = f"{'Completed' if completed else 'Started'} {item_label}"
                    if completed and kind == "agentMessage":
                        text = _as_str(item.get("text")) or ""
                        if text:
                            all_messages.append(text)
                            if item.get("phase") == "final_answer":
                                final_messages.append(text)
                            label = text[:200]
                    last_step = label[:120]
                    if progress_cb:
                        progress_cb(tid, turn_id, effective_model, effective_effort, "inProgress", label)
                    if milestone_cb:
                        milestone_cb(kind, label)
                elif method == "turn/completed":
                    turn = _as_dict(params.get("turn"))
                    completed_turn_id = _as_str(turn.get("id"))
                    if turn_id and completed_turn_id and completed_turn_id != turn_id:
                        continue
                    status = _as_str(turn.get("status"))
                    if status != "completed":
                        err = turn.get("error") or status
                        raise RuntimeError(f"Codex turn did not complete cleanly: {err}")

                    output_text = "\n\n".join(final_messages or all_messages).strip()
                    if not output_text:
                        raise RuntimeError("Codex completed the turn without returning any text.")

                    with self._state_lock:
                        if tid in self._threads:
                            self._threads[tid]["model"] = effective_model
                            self._threads[tid]["reasoning_effort"] = effective_effort
                            self._threads[tid]["last_used"] = time.time()
                            self._threads[tid]["turn_count"] = _as_int(self._threads[tid].get("turn_count")) + 1

                    return {
                        "status": "completed",
                        "thread_id": tid,
                        "turn_id": completed_turn_id or turn_id,
                        "model": effective_model,
                        "reasoning_effort": effective_effort,
                        "sandbox": _normalize_sandbox(meta.get("sandbox")) or sandbox,
                        "cwd": cwd,
                        "duration_ms": int((time.monotonic() - t0) * 1000),
                        "token_usage": token_usage,
                        "text": output_text,
                    }
        finally:
            with self._state_lock:
                if self._thread_queues.get(tid) is event_queue:
                    self._thread_queues.pop(tid)

    def _try_interrupt(self, thread_id: str, turn_id: str | None) -> bool:
        """向子进程发送 `turn/interrupt` 中断当前轮次，返回 RPC 是否成功送达。"""
        if not turn_id:
            return False
        try:
            self._request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout_sec=5.0)
            return True
        except RuntimeError:
            return False

    def _mark_turn_unsettled(
        self,
        thread_id: str,
        turn_id: str | None,
        *,
        sandbox: str,
        cwd: str,
        proc_gen: int,
        min_completed_seq: int = 0,
    ) -> bool:
        """在状态锁内原子核对进程代次是否已退出或本次轮次是否已完成；否则登记终态未知并返回 `False`。"""
        with self._state_lock:
            if proc_gen <= self._exited_proc_gen or (self._proc is not None and self._proc.poll() is not None):
                return True
            for rec_seq, rec_gen, rec_thread, rec_turn in self._completed_turns:
                if rec_seq > min_completed_seq and rec_gen == proc_gen and rec_thread == thread_id:
                    if turn_id is None or (rec_turn is not None and rec_turn == turn_id):
                        return True
            self._unsettled_threads[thread_id] = (proc_gen, turn_id)
            if _normalize_sandbox(sandbox) == "workspace-write":
                self._unsettled_write_paths[thread_id] = (proc_gen, Path(cwd).expanduser().resolve())
            return False

    def _matches_turn_completed(self, event: dict[str, Any], turn_id: str | None) -> bool:
        """严格校验事件是否为匹配目标 `turn_id` 的 `turn/completed` 终态通知。"""
        if event.get("method") != "turn/completed":
            return False
        completed_tid = _as_str(_as_dict(_as_dict(event.get("params")).get("turn")).get("id"))
        if turn_id is not None:
            return completed_tid == turn_id
        return True

    def _drain_settlement_queue(
        self,
        event_queue: Queue[dict[str, Any] | None],
        turn_id: str | None,
        *,
        wait_sec: float,
    ) -> bool:
        """在指定等待窗口内消费队列，核验是否已收到匹配的 `turn/completed` 或进程确已退出。"""
        deadline = time.monotonic() + max(0.0, wait_sec)
        while True:
            remaining = deadline - time.monotonic()
            try:
                event = event_queue.get_nowait() if remaining <= 0 else event_queue.get(timeout=min(remaining, 0.2))
            except Empty:
                if remaining <= 0:
                    return False
                continue
            if event is None:
                return self._proc is not None and self._proc.poll() is not None
            if self._matches_turn_completed(event, turn_id):
                return True

    def _settle_aborted_turn(
        self,
        thread_id: str,
        turn_id: str | None,
        event_queue: Queue[dict[str, Any] | None],
        *,
        sandbox: str,
        cwd: str,
        proc_gen: int,
        min_completed_seq: int = 0,
    ) -> bool:
        """单一路径中断轮次并核验远端终态；即使 interrupt 失败也检查已入队的终态事件。"""
        if self._drain_settlement_queue(event_queue, turn_id, wait_sec=0.0):
            return True
        sent = self._try_interrupt(thread_id, turn_id)
        wait_window = _INTERRUPT_SETTLE_TIMEOUT_SEC if sent else 0.1
        if self._drain_settlement_queue(event_queue, turn_id, wait_sec=wait_window):
            return True
        if self._proc is not None and self._proc.poll() is not None:
            return True
        return self._mark_turn_unsettled(
            thread_id,
            turn_id,
            sandbox=sandbox,
            cwd=cwd,
            proc_gen=proc_gen,
            min_completed_seq=min_completed_seq,
        )

    def ask(
        self,
        *,
        prompt: str,
        model: str | None = None,
        reasoning_effort: str | None = None,
        thread_id: str | None = None,
        cwd: str | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """在严格 `read-only` 沙箱中同步向 Codex 提问，并记录遥测数据。"""
        if self._closed:
            raise RuntimeError("CodexAppServerClient has been shut down.")
        effective_timeout = _resolve_timeout(timeout_sec, 600.0)
        clean_cwd = _strip_optional(cwd)
        clean_model = _strip_optional(model)
        clean_effort = _strip_optional(reasoning_effort)
        clean_thread_id = _strip_optional(thread_id)
        # 仅当显式传入非空白 cwd 时才校验工作区范围；否则隔离到空只读临时目录
        target_cwd = _normalize_and_validate_cwd(clean_cwd) if clean_cwd else self._get_ask_cwd()
        cwd_identity = _dir_identity(Path(target_cwd))
        check_allowed_roots = bool(clean_cwd)
        defaults = read_codex_defaults()
        call_id = self.telemetry.start_call(
            tool="codex_ask",
            model=clean_model or defaults["default_model"],
            reasoning_effort=clean_effort or defaults["default_reasoning_effort"],
            sandbox="read-only",
            cwd=target_cwd,
            prompt=prompt,
            thread_id=clean_thread_id,
        )
        t0 = time.monotonic()

        def _on_progress(
            tid: str,
            _turn_id: str | None,
            m: str | None,
            e: str | None,
            _st: str,
            note: str | None,
        ) -> None:
            self.telemetry.update_call(call_id, thread_id=tid, model=m, reasoning_effort=e, progress_note=note)

        try:
            with self._thread_turn_lock(clean_thread_id):
                res = self._execute_turn(
                    prompt=prompt,
                    cwd=target_cwd,
                    sandbox="read-only",
                    model=clean_model,
                    reasoning_effort=clean_effort,
                    thread_id=clean_thread_id,
                    timeout_sec=effective_timeout,
                    progress_cb=_on_progress,
                    milestone_cb=lambda kind, label: self.telemetry.record_step(call_id, kind, label),
                    cwd_identity=cwd_identity,
                    check_allowed_roots=check_allowed_roots,
                )
            raw_usage = res.get("token_usage")
            usage = cast(TokenUsage, raw_usage) if isinstance(raw_usage, dict) else None
            self.telemetry.finish_call(
                call_id,
                status="completed",
                model=_as_str(res.get("model")),
                reasoning_effort=_as_str(res.get("reasoning_effort")),
                sandbox=_as_str(res.get("sandbox")),
                cwd=_as_str(res.get("cwd")),
                thread_id=_as_str(res.get("thread_id")),
                duration_ms=_as_int(res.get("duration_ms")),
                token_usage=usage,
                summary_preview=_as_str(res.get("text")) or "",
            )
            return res
        except Exception as exc:
            self.telemetry.finish_call(
                call_id,
                status="failed",
                duration_ms=int((time.monotonic() - t0) * 1000),
                error=str(exc),
            )
            raise

    def run_task(
        self,
        *,
        prompt: str,
        cwd: str,
        model: str | None = None,
        reasoning_effort: str | None = None,
        sandbox: str = "workspace-write",
        thread_id: str | None = None,
        timeout_sec: float | None = None,
        progress_cb: ProgressCallback | None = None,
        milestone_cb: MilestoneCallback | None = None,
        _telemetry_tool: str = "codex_run_task",
        _job_id: str | None = None,
        _cancel_check: Callable[[], bool] | None = None,
        _cwd_identity: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        """在指定工作目录同步执行编程任务，并在前后执行 Git 文件变更快照审计。"""
        if self._closed:
            raise RuntimeError("CodexAppServerClient has been shut down.")
        if sandbox not in {"read-only", "workspace-write"}:
            raise ValueError("sandbox must be 'read-only' or 'workspace-write'.")
        normalized_cwd = _normalize_and_validate_cwd(cwd)
        cwd_identity = _cwd_identity if _cwd_identity is not None else _dir_identity(Path(normalized_cwd))
        effective_timeout = _resolve_timeout(timeout_sec, 900.0)
        clean_model = _strip_optional(model)
        clean_effort = _strip_optional(reasoning_effort)
        clean_thread_id = _strip_optional(thread_id)

        defaults = read_codex_defaults()
        call_id = self.telemetry.start_call(
            tool=_telemetry_tool,
            model=clean_model or defaults["default_model"],
            reasoning_effort=clean_effort or defaults["default_reasoning_effort"],
            sandbox=sandbox,
            cwd=normalized_cwd,
            prompt=prompt,
            thread_id=clean_thread_id,
            job_id=_job_id,
        )
        t0 = time.monotonic()

        def _combined_progress(
            tid: str,
            turn_id: str | None,
            m: str | None,
            e: str | None,
            st: str,
            note: str | None,
        ) -> None:
            self.telemetry.update_call(call_id, thread_id=tid, model=m, reasoning_effort=e, progress_note=note)
            if progress_cb:
                progress_cb(tid, turn_id, m, e, st, note)

        def _combined_milestone(kind: str, label: str) -> None:
            self.telemetry.record_step(call_id, kind, label)
            if milestone_cb:
                milestone_cb(kind, label)

        try:
            # 对同一或重叠工作区的 workspace-write 任务严格串行化，防止多任务并发改写并污染 Git 差异审计
            write_lock_cwd = normalized_cwd if sandbox == "workspace-write" else None
            with self._cwd_write_lock(write_lock_cwd, cancel_check=_cancel_check), self._thread_turn_lock(
                clean_thread_id
            ):
                if _cancel_check and _cancel_check():
                    raise RuntimeError("Task was cancelled before starting.")
                # 持锁后再核验工作目录归属与身份，防止等锁期间目录被替换为符号链接/junction
                normalized_cwd = _revalidate_cwd_identity(normalized_cwd, cwd_identity, check_allowed_roots=True)
                # read-only 模式跳过宿主 Git 快照，避免在 Codex 沙箱外读取仓库配置与文件
                before_map = get_git_status_map(normalized_cwd) if sandbox == "workspace-write" else None
                result = self._execute_turn(
                    prompt=prompt,
                    cwd=normalized_cwd,
                    sandbox=sandbox,
                    model=clean_model,
                    reasoning_effort=clean_effort,
                    thread_id=clean_thread_id,
                    timeout_sec=effective_timeout,
                    progress_cb=_combined_progress,
                    milestone_cb=_combined_milestone,
                    cancel_check=_cancel_check,
                    cwd_identity=cwd_identity,
                    check_allowed_roots=True,
                )
                if sandbox == "workspace-write":
                    # 后置宿主 Git 审计前再次核验目录归属与身份
                    normalized_cwd = _revalidate_cwd_identity(normalized_cwd, cwd_identity, check_allowed_roots=True)
                    delta: dict[str, Any] = dict(compute_git_delta(normalized_cwd, before_map))
                else:
                    # read-only 模式显式标明跳过宿主 Git 审计，不伪报 is_git_repo=False
                    delta = {"git_audit_skipped": True, "changed_files": [], "diff_stat": ""}
                result.update(delta)
            raw_usage = result.get("token_usage")
            usage = cast(TokenUsage, raw_usage) if isinstance(raw_usage, dict) else None
            self.telemetry.finish_call(
                call_id,
                status="completed",
                model=_as_str(result.get("model")),
                reasoning_effort=_as_str(result.get("reasoning_effort")),
                sandbox=_as_str(result.get("sandbox")),
                cwd=_as_str(result.get("cwd")),
                thread_id=_as_str(result.get("thread_id")),
                duration_ms=_as_int(result.get("duration_ms")),
                token_usage=usage,
                summary_preview=_as_str(result.get("text")) or "",
                changed_files=delta["changed_files"],
                diff_stat=delta["diff_stat"],
            )
            return result
        except Exception as exc:
            status = "cancelled" if (_cancel_check and _cancel_check()) else "failed"
            self.telemetry.finish_call(
                call_id,
                status=status,
                duration_ms=int((time.monotonic() - t0) * 1000),
                error=str(exc),
            )
            raise

    def _evict_completed_jobs_locked(self) -> None:
        """在持有状态锁时仅淘汰已进入终态的最老后台任务，保证存活 worker 永不被提前移除。"""
        if len(self._jobs) < MAX_JOBS:
            return
        for old_id in list(self._jobs.keys()):
            if len(self._jobs) < MAX_JOBS:
                break
            if self._jobs[old_id].get("status") not in _ACTIVE_JOB_STATUSES:
                self._jobs.pop(old_id, None)

    def start_task(
        self,
        *,
        prompt: str,
        cwd: str,
        model: str | None = None,
        reasoning_effort: str | None = None,
        sandbox: str = "workspace-write",
        thread_id: str | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """在后台守护线程异步启动 Codex 长任务，立即返回可供轮询的 `job_id` 初始快照。"""
        if self._closed:
            raise RuntimeError("CodexAppServerClient has been shut down.")
        if sandbox not in {"read-only", "workspace-write"}:
            raise ValueError("sandbox must be 'read-only' or 'workspace-write'.")
        normalized_cwd = _normalize_and_validate_cwd(cwd)
        cwd_identity = _dir_identity(Path(normalized_cwd))
        effective_timeout = _resolve_timeout(timeout_sec, 1800.0)
        clean_model = _strip_optional(model)
        clean_effort = _strip_optional(reasoning_effort)
        clean_thread_id = _strip_optional(thread_id)

        defaults = read_codex_defaults()
        expected_model = clean_model or defaults["default_model"]
        expected_effort = clean_effort or defaults["default_reasoning_effort"]
        job_id = uuid.uuid4().hex[:10]
        cancel_event = threading.Event()

        steps: list[dict[str, str]] = []
        job: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "_cancel_event": cancel_event,
            "cwd": normalized_cwd,
            "sandbox": sandbox,
            "model": expected_model,
            "reasoning_effort": expected_effort,
            "thread_id": clean_thread_id,
            "turn_id": None,
            "started_at": time.monotonic(),
            "finished_at": None,
            "progress_note": "starting",
            "steps": steps,
            "result": None,
            "error": None,
        }
        with self._state_lock:
            if self._closed:
                raise RuntimeError("CodexAppServerClient has been shut down.")
            active_count = sum(1 for existing in self._jobs.values() if existing.get("status") in _ACTIVE_JOB_STATUSES)
            if active_count >= MAX_CONCURRENT_ASYNC_TASKS:
                raise RuntimeError(
                    f"Too many concurrent background tasks (limit {MAX_CONCURRENT_ASYNC_TASKS}). "
                    "Wait for an active task to finish or cancel one first."
                )
            self._evict_completed_jobs_locked()
            self._jobs[job_id] = job

        def _on_progress(
            tid: str,
            turn_id: str | None,
            m: str | None,
            e: str | None,
            _st: str,
            note: str | None,
        ) -> None:
            with self._state_lock:
                j = self._jobs.get(job_id)
                if not j:
                    return
                j["thread_id"] = tid
                if turn_id:
                    j["turn_id"] = turn_id
                if m:
                    j["model"] = m
                if e:
                    j["reasoning_effort"] = e
                if note and not cancel_event.is_set():
                    j["progress_note"] = note

        def _on_milestone(kind: str, label: str) -> None:
            with self._state_lock:
                j = self._jobs.get(job_id)
                if not j:
                    return
                job_steps = cast(list[dict[str, str]], j["steps"])
                job_steps.append(
                    {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), "kind": kind, "label": label}
                )
                del job_steps[:-12]

        def _worker() -> None:
            try:
                res = self.run_task(
                    prompt=prompt,
                    cwd=normalized_cwd,
                    model=clean_model,
                    reasoning_effort=clean_effort,
                    sandbox=sandbox,
                    thread_id=clean_thread_id,
                    timeout_sec=effective_timeout,
                    progress_cb=_on_progress,
                    milestone_cb=_on_milestone,
                    _telemetry_tool="codex_start_task",
                    _job_id=job_id,
                    _cancel_check=cancel_event.is_set,
                    _cwd_identity=cwd_identity,
                )
                with self._state_lock:
                    j = self._jobs.get(job_id)
                    if j is None:
                        return
                    if cancel_event.is_set():
                        j["status"] = "cancelled"
                        j["progress_note"] = "cancelled"
                        j["finished_at"] = time.monotonic()
                        j["result"] = None
                        j["error"] = None
                    else:
                        j["status"] = "completed"
                        j["finished_at"] = time.monotonic()
                        j["model"] = res.get("model")
                        j["reasoning_effort"] = res.get("reasoning_effort")
                        j["thread_id"] = res.get("thread_id")
                        j["turn_id"] = res.get("turn_id")
                        j["result"] = res
            except Exception as exc:
                with self._state_lock:
                    j = self._jobs.get(job_id)
                    if j is None:
                        return
                    j["finished_at"] = time.monotonic()
                    if cancel_event.is_set():
                        j["status"] = "cancelled"
                        j["progress_note"] = "cancelled"
                        j["error"] = None
                    else:
                        j["status"] = "failed"
                        j["error"] = str(exc)

        try:
            threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            with self._state_lock:
                self._jobs.pop(job_id, None)
            raise
        return {
            "job_id": job_id,
            "status": "running",
            "model": expected_model,
            "reasoning_effort": expected_effort,
            "sandbox": sandbox,
            "thread_id": clean_thread_id,
            "cwd": normalized_cwd,
            "progress_note": "starting",
            "steps": [],
        }

    def task_status(self, job_id: str) -> dict[str, Any]:
        """查询指定后台异步任务的实时状态、已耗时、执行步骤与最终结果。"""
        with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                raise ValueError(f"Unknown job_id: {job_id}")
            snapshot = dict(job)
            snapshot["steps"] = [
                dict(cast(dict[str, Any], step)) for step in _as_list(job.get("steps")) if isinstance(step, dict)
            ]
        snapshot.pop("cancel_requested", None)
        snapshot.pop("_cancel_event", None)
        finished_raw = snapshot.pop("finished_at", None)
        end_time = float(finished_raw) if isinstance(finished_raw, (int, float)) else time.monotonic()
        started_at = _as_float(snapshot.pop("started_at", None), end_time)
        # 任务进入终态后冻结 elapsed_ms，避免轮询已结束任务时耗时持续增长
        snapshot["elapsed_ms"] = max(0, int((end_time - started_at) * 1000))
        return snapshot

    def cancel_task(self, job_id: str) -> dict[str, Any]:
        """请求取消后台异步任务：置位不可撤销取消事件并先进入 `cancelling`，由 worker 单一路径下发中断并收敛终态。"""
        with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                raise ValueError(f"Unknown job_id: {job_id}")
            prev_status = job.get("status")
            is_active = prev_status in _ACTIVE_JOB_STATUSES
            if prev_status == "running":
                job["status"] = "cancelling"
                job["progress_note"] = "cancelling"
            if is_active:
                cancel_ev = job.get("_cancel_event")
                if isinstance(cancel_ev, threading.Event):
                    cancel_ev.set()
                self._write_cond.notify_all()
        return self.task_status(job_id)

    def manage_threads(self, action: str, thread_id: str | None = None) -> dict[str, Any]:
        """管理已跟踪的 Codex 会话线程：支持 `list`（列出）、`close`（移除单个）与 `reset`（重启进程）。"""
        if action == "list":
            with self._state_lock:
                threads = [dict(v) for v in self._threads.values()]
            return {"action": "list", "count": len(threads), "threads": threads}

        if action == "close":
            if not thread_id:
                raise ValueError("thread_id is required when action is 'close'.")
            with self._state_lock:
                removed = self._threads.pop(thread_id, None)
                if thread_id not in self._thread_lock_users:
                    self._thread_locks.pop(thread_id, None)
            return {
                "action": "close",
                "thread_id": thread_id,
                "closed": removed is not None,
            }

        if action == "reset":
            with self._lifecycle_lock:
                if not self._terminate_proc_locked():
                    raise RuntimeError(
                        "Failed to confirm Codex app-server termination during reset; write locks preserved."
                    )
                with self._state_lock:
                    cleared = len(self._threads)
                    self._clear_threads_locked()
                    self._exited_proc_gen = max(self._exited_proc_gen, self._proc_gen)
                    self._proc_gen += 1
                    self._unsettled_threads.clear()
                    self._unsettled_write_paths.clear()
                    self._write_cond.notify_all()
            return {"action": "reset", "cleared_threads": cleared}

        raise ValueError("action must be one of: 'list', 'close', 'reset'.")

    def get_telemetry(self, limit: int = 50) -> dict[str, Any]:
        """读取遥测统计快照并附带当前缓存的官方配额信息。"""
        defaults = read_codex_defaults()
        exe_path: str | None = None
        try:
            exe_path = self.codex_exe
        except FileNotFoundError:
            exe_path = None
        snap: dict[str, Any] = dict(
            self.telemetry.get_snapshot(
                limit=limit,
                defaults={
                    "default_model": defaults["default_model"],
                    "default_reasoning_effort": defaults["default_reasoning_effort"],
                    "codex_exe": exe_path,
                },
            )
        )
        cached_quota = self.get_cached_rate_limits()
        if cached_quota is not None:
            snap["quota"] = cached_quota
        return snap

    def clear_telemetry(self) -> dict[str, Any]:
        """清空本地历史遥测记录文件；若清理失败则抛出 `RuntimeError` 以便调用方与 UI 如实感知。"""
        result = dict(self.telemetry.clear())
        if not result.get("cleared"):
            raise RuntimeError(str(result.get("error") or "Failed to clear telemetry history."))
        return result

    def _load_quota_disk_cache(self) -> None:
        """启动时从本地磁盘恢复上次有效的配额缓存，避免 UI 首次加载时长时间空白。"""
        try:
            if not safe_is_file(self._quota_cache_path):
                return
            decoded: Any = json.loads(self._quota_cache_path.read_text(encoding="utf-8"))
            if isinstance(decoded, dict):
                data = cast(dict[str, Any], decoded)
                if data.get("available"):
                    age = max(0.0, time.time() - _as_float(data.get("fetched_at")))
                    self._quota_cache = (time.monotonic() - age, data)
        except (OSError, ValueError):
            pass

    def _save_quota_disk_cache(self, payload: dict[str, Any]) -> None:
        """将有效的官方配额快照原子写入本地磁盘缓存文件。"""
        if not payload.get("available"):
            return
        try:
            atomic_write_text(
                self._quota_cache_path,
                json.dumps(payload, ensure_ascii=False),
                private=True,
            )
        except OSError:
            pass

    def get_cached_rate_limits(self) -> dict[str, Any] | None:
        """非阻塞返回内存/磁盘缓存中的官方配额信息；API Key 模式下返回说明性占位对象。"""
        if self._allow_api_key():
            return {
                "available": False,
                "mode": "api_key",
                "reason": "API Key billing mode has no 5h/weekly subscription window.",
                "primary": None,
                "secondary": None,
                "plan_type": None,
                "reset_credits_available": 0,
            }
        with self._state_lock:
            cached = self._quota_cache
        return dict(cached[1]) if cached is not None else None

    def _fetch_rate_limits_live(self) -> dict[str, Any]:
        """实时调用 `account/rateLimits/read` 获取官方 5 小时与每周额度窗口并刷新缓存。"""
        now = time.monotonic()
        try:
            self.ensure_started()
            raw = self._request("account/rateLimits/read", {}, timeout_sec=15.0)
            rl = _as_dict(raw.get("rateLimits"))
            primary_raw = rl.get("primary")
            secondary_raw = rl.get("secondary")
            primary = cast(dict[str, Any], primary_raw) if isinstance(primary_raw, dict) else None
            secondary = cast(dict[str, Any], secondary_raw) if isinstance(secondary_raw, dict) else None
            reset_credits = _as_dict(raw.get("rateLimitResetCredits"))

            def _fmt_window(win: dict[str, Any] | None) -> dict[str, Any] | None:
                if win is None:
                    return None
                used = _as_int(win.get("usedPercent"))
                return {
                    "used_percent": max(0, min(100, used)),
                    "remaining_percent": max(0, min(100, 100 - used)),
                    "window_minutes": _as_int(win.get("windowDurationMins")),
                    "resets_at": win.get("resetsAt"),
                }

            payload: dict[str, Any] = {
                "available": bool(primary or secondary),
                "mode": "chatgpt_official",
                "ordinary_usage_allowed": bool(raw.get("ordinaryUsageAllowed", True)),
                "plan_type": rl.get("planType") or self._account.get("planType"),
                "primary": _fmt_window(primary),
                "secondary": _fmt_window(secondary),
                "reset_credits_available": _as_int(reset_credits.get("availableCount")),
                "fetched_at": int(time.time()),
            }
        except (OSError, RuntimeError) as exc:
            payload = {
                "available": False,
                "mode": "unavailable",
                "reason": str(exc),
                "primary": None,
                "secondary": None,
                "plan_type": self._account.get("planType"),
                "reset_credits_available": 0,
            }

        with self._state_lock:
            if payload.get("available") or self._quota_cache is None:
                self._quota_cache = (now, payload)
        self._save_quota_disk_cache(payload)
        return dict(payload)

    def get_rate_limits(self, *, force: bool = False) -> dict[str, Any]:
        """读取官方 5 小时/每周配额限制，采用带磁盘持久化的 SWR 缓存策略（60 秒新鲜期）。"""
        now = time.monotonic()
        if self._allow_api_key():
            return self.get_cached_rate_limits() or {}

        should_refresh = False
        with self._state_lock:
            cached = self._quota_cache
            if not force and cached is not None and (now - cached[0]) >= 60.0 and not self._quota_refreshing:
                # 在同一把锁内原子检查并置位单飞标记，避免并发请求同时触发多次后台刷新
                self._quota_refreshing = True
                should_refresh = True

        if not force and cached is not None:
            if should_refresh:

                def _bg_refresh() -> None:
                    try:
                        self._fetch_rate_limits_live()
                    finally:
                        with self._state_lock:
                            self._quota_refreshing = False

                try:
                    threading.Thread(target=_bg_refresh, daemon=True).start()
                except Exception:
                    with self._state_lock:
                        self._quota_refreshing = False
            return dict(cached[1])

        return self._fetch_rate_limits_live()
