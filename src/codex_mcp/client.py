"""Persistent official OpenAI Codex app-server client."""

from __future__ import annotations

import atexit
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid

from codex_mcp.__version__ import __version__
from codex_mcp._platform import (
    atomic_write_text,
    inspect_ui_bundles,
    popen_kwargs,
    safe_home,
    safe_is_dir,
    safe_is_file,
    terminate_process_tree,
)
from codex_mcp.discovery import find_codex_exe, read_codex_defaults, resolve_launch_command
from codex_mcp.git_audit import compute_git_delta, get_git_status_map
from codex_mcp.telemetry import TelemetryStore, _normalize_token_usage


_ITEM_LABELS = {
    "commandExecution": "command execution",
    "fileChange": "file changes",
    "reasoning": "reasoning",
    "agentMessage": "agent message",
    "mcpToolCall": "MCP tool call",
    "dynamicToolCall": "dynamic tool call",
    "webSearch": "web search",
    "plan": "plan",
}

MAX_JOBS = 200
MAX_CONCURRENT_ASYNC_TASKS = 8
MAX_RPC_LINE_BYTES = 16 * 1024 * 1024

_SAFE_ENV_ALLOWLIST = frozenset(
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
_EXACT_SECRET_ENV_KEYS = frozenset(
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
_SECRET_ENV_SUFFIXES = (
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


def _resolve_timeout(explicit: float | None, fallback: float) -> float:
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
    try:
        resolved = str(Path(path_str).expanduser().resolve())
    except OSError:
        resolved = os.path.abspath(path_str)
    return os.path.normcase(resolved) if sys.platform == "win32" else resolved


_WRAPPER_ENV_KEYS = frozenset(
    {
        "UV_RUN_RECURSION_DEPTH",
        "VIRTUAL_ENV",
    }
)
_PACKAGE_SRC_DIR = _norm_path_for_cmp(str(Path(__file__).resolve().parents[1]))


def _sanitize_pythonpath(value: str) -> str | None:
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
    upper = key.upper()
    if upper in {"OPENAI_API_KEY", "CODEX_API_KEY"}:
        return not allow_api_key
    if upper in _SAFE_ENV_ALLOWLIST:
        return False
    if upper.startswith("AWS_") or upper in _EXACT_SECRET_ENV_KEYS:
        return True
    return upper.endswith(_SECRET_ENV_SUFFIXES)


def _allowed_roots_from_env() -> list[Path]:
    raw = os.environ.get("CODEX_ALLOWED_ROOTS", "").strip()
    if not raw:
        return []
    roots: list[Path] = []
    for part in raw.split(os.pathsep):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            roots.append(Path(cleaned).expanduser().resolve())
        except OSError as exc:
            raise ValueError(f"Invalid entry in CODEX_ALLOWED_ROOTS '{cleaned}': {exc}") from exc
    return roots


def _normalize_and_validate_cwd(cwd: str) -> str:
    try:
        resolved = Path(cwd).expanduser().resolve()
    except OSError as exc:
        raise ValueError(f"Invalid working directory '{cwd}': {exc}") from exc
    if not safe_is_dir(resolved):
        raise ValueError(f"Working directory does not exist: {cwd}")

    allowed_roots = _allowed_roots_from_env()
    if allowed_roots:
        for root in allowed_roots:
            try:
                if resolved.is_relative_to(root):
                    break
            except ValueError:
                continue
        else:
            raise ValueError(f"Working directory '{resolved}' is outside CODEX_ALLOWED_ROOTS.")

    return str(resolved)


class _PendingRequest:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.response: dict[str, Any] | None = None


class CodexAppServerClient:
    """Thread-safe persistent wrapper around official `codex app-server --stdio`."""

    def __init__(self, codex_exe: str | None = None, *, data_dir: Path | str | None = None) -> None:
        self._explicit_exe = codex_exe
        self._resolved_exe: str | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._lifecycle_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._next_id = 1
        self._pending: dict[int, _PendingRequest] = {}
        self._thread_queues: dict[str, Queue[dict[str, Any] | None]] = {}
        self._threads: dict[str, dict[str, Any]] = {}
        self._thread_locks: dict[str, threading.Lock] = {}
        self._thread_lock_users: dict[str, int] = {}
        self._stderr_tail: deque[str] = deque(maxlen=60)
        self._stderr_thread: threading.Thread | None = None
        self._jobs: dict[str, dict[str, Any]] = {}
        self._user_agent: str | None = None
        self._account: dict[str, Any] = {}
        self._ask_cwd: str | None = None
        self._quota_cache: tuple[float, dict[str, Any]] | None = None
        self._quota_refreshing = False
        self.telemetry = TelemetryStore(data_dir=data_dir)
        self._quota_cache_path = self.telemetry.data_dir / "codex-mcp-quota-cache.json"
        self._load_quota_disk_cache()
        atexit.register(self.shutdown)

    @property
    def codex_exe(self) -> str:
        if not self._resolved_exe or not safe_is_file(self._resolved_exe):
            self._resolved_exe = find_codex_exe(self._explicit_exe)
        return self._resolved_exe

    def _get_ask_cwd(self) -> str:
        if self._ask_cwd and safe_is_dir(self._ask_cwd):
            return self._ask_cwd
        self._ask_cwd = str(Path(tempfile.mkdtemp(prefix="codex-mcp-ask-")).resolve())
        return self._ask_cwd

    def _allow_api_key(self) -> bool:
        return os.environ.get("CODEX_ALLOW_API_KEY", "").strip().lower() in {"1", "true", "yes"}

    def _build_env(self) -> dict[str, str]:
        allow_api_key = self._allow_api_key()
        env: dict[str, str] = {}
        for k, v in os.environ.items():
            upper = k.upper()
            if upper in _WRAPPER_ENV_KEYS or _is_secret_env_key(k, allow_api_key=allow_api_key):
                continue
            if upper == "PYTHONPATH":
                cleaned = _sanitize_pythonpath(v)
                if cleaned is None:
                    continue
                env[k] = cleaned
                continue
            env[k] = v
        return env

    def _send_json(self, payload: dict[str, Any]) -> None:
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
        with self._state_lock:
            tail = "\n".join(self._stderr_tail if stderr_tail is None else stderr_tail)
        if tail:
            message += f"\nCodex app-server stderr:\n{tail}"
        return RuntimeError(message)

    def _read_stderr(self, proc: subprocess.Popen[str], tail: deque[str]) -> None:
        assert proc.stderr is not None
        with proc.stderr:
            for line in proc.stderr:
                with self._state_lock:
                    tail.append(line.rstrip())

    def _reader_loop(self, proc: subprocess.Popen[str], stderr_thread: threading.Thread) -> None:
        try:
            assert proc.stdout is not None
            while True:
                raw_line = proc.stdout.readline(MAX_RPC_LINE_BYTES + 1)
                if not raw_line:
                    break
                if len(raw_line) > MAX_RPC_LINE_BYTES and not raw_line.endswith("\n"):
                    # Drain oversized frame without buffering unbounded memory
                    while True:
                        chunk = proc.stdout.readline(65536)
                        if not chunk or chunk.endswith("\n"):
                            break
                    continue
                if self._proc is not proc:
                    break
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    event = json.loads(raw_line)
                except ValueError:
                    continue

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

                if "id" in event and "method" not in event:
                    req_id = event["id"]
                    with self._state_lock:
                        pending = self._pending.get(req_id)
                    if pending is not None:
                        pending.response = event
                        pending.event.set()
                    continue

                params = event.get("params") or {}
                thread_id = params.get("threadId")
                if thread_id:
                    with self._state_lock:
                        queue = self._thread_queues.get(thread_id)
                    if queue is not None:
                        queue.put(event)
        finally:
            stderr_thread.join(timeout=0.5)
            with self._state_lock:
                if self._proc is proc:
                    self._notify_disconnected_locked()

    def _notify_disconnected_locked(self) -> None:
        for pending in self._pending.values():
            pending.event.set()
        for queue in self._thread_queues.values():
            queue.put(None)

    def _request(self, method: str, params: dict[str, Any], timeout_sec: float = 30.0) -> dict[str, Any]:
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
                err = pending.response["error"]
                raise RuntimeError(f"Codex {method} failed: {err.get('message', err)}")
            return pending.response.get("result") or {}
        finally:
            with self._state_lock:
                self._pending.pop(req_id, None)

    def ensure_started(self) -> None:
        with self._lifecycle_lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            self._start_locked()

    def _start_locked(self) -> None:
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
        self._proc = proc
        stderr_thread = threading.Thread(target=self._read_stderr, args=(proc, self._stderr_tail), daemon=True)
        self._stderr_thread = stderr_thread
        stderr_thread.start()
        threading.Thread(target=self._reader_loop, args=(proc, stderr_thread), daemon=True).start()

        try:
            init_res = self._request(
                "initialize",
                {"clientInfo": {"name": "codex_mcp", "version": __version__}},
                timeout_sec=20.0,
            )
            self._user_agent = init_res.get("userAgent")
            self._send_json({"method": "initialized"})

            acct_res = self._request("account/read", {"refreshToken": False}, timeout_sec=15.0)
            account = acct_res.get("account") or {}
            if not self._allow_api_key() and account.get("type") != "chatgpt":
                raise RuntimeError(
                    "Codex app-server did not report an active ChatGPT login. Run `codex login` first."
                )
            self._account = account
        except Exception as exc:
            self._terminate_proc_locked()
            message = str(exc).partition("\nCodex app-server stderr:\n")[0]
            raise self._app_server_error(message) from exc

    def _terminate_proc_locked(self) -> None:
        with self._state_lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        try:
            terminate_process_tree(proc, timeout=5.0)
        finally:
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=0.5)
                self._stderr_thread = None
            with self._state_lock:
                self._notify_disconnected_locked()
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def shutdown(self) -> None:
        with self._lifecycle_lock:
            self._terminate_proc_locked()
            with self._state_lock:
                self._clear_threads_locked()
        if self._ask_cwd and safe_is_dir(self._ask_cwd):
            shutil.rmtree(self._ask_cwd, ignore_errors=True)
            self._ask_cwd = None

    def list_models(self) -> dict[str, Any]:
        self.ensure_started()
        defaults = read_codex_defaults()
        live = self._request("model/list", {}, timeout_sec=15.0)
        cached = defaults.get("cached_models") or {}

        models: list[dict[str, Any]] = []
        for entry in live.get("data") or []:
            model_id = entry.get("id") or entry.get("model")
            if not model_id:
                continue
            cache_meta = cached.get(model_id) or {}
            supported = cache_meta.get("supported_reasoning_levels") or [
                lvl.get("effort")
                for lvl in (entry.get("supportedReasoningEfforts") or [])
                if lvl.get("effort")
            ]
            models.append(
                {
                    "id": model_id,
                    "display_name": entry.get("displayName") or cache_meta.get("display_name") or model_id,
                    "description": entry.get("description") or cache_meta.get("description") or "",
                    "default_reasoning_effort": (
                        entry.get("defaultReasoningEffort")
                        or cache_meta.get("default_reasoning_level")
                    ),
                    "supported_reasoning_efforts": supported,
                    "is_cli_default": bool(entry.get("isDefault")),
                    "is_configured_default": model_id == defaults.get("default_model"),
                }
            )

        return {
            "codex_exe": self.codex_exe,
            "user_agent": self._user_agent,
            "account": {
                "type": self._account.get("type"),
                "plan_type": self._account.get("planType"),
            },
            "configured_default_model": defaults.get("default_model"),
            "configured_default_reasoning_effort": defaults.get("default_reasoning_effort"),
            "models": models,
        }

    def run_doctor(self) -> dict[str, Any]:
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
            "configured_default_model": defaults.get("default_model"),
            "configured_default_reasoning_effort": defaults.get("default_reasoning_effort"),
            "model_count": 0,
            "ui_bundles": bundles,
        }
        errors: list[str] = []
        if sys.version_info < (3, 11):
            errors.append("Python 3.11 or newer is required.")

        for info in bundles.values():
            if not info.get("size_bytes"):
                errors.append(f"UI bundle is missing or empty: {info['path']}")

        try:
            report["codex_exe"] = self.codex_exe
            self.ensure_started()
            models = self.list_models()
            for key in ("user_agent", "account", "configured_default_model", "configured_default_reasoning_effort"):
                report[key] = models[key]
            report["model_count"] = len(models["models"])
            acct_type = (report["account"] or {}).get("type")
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
    def _thread_turn_lock(self, thread_id: str | None) -> Iterator[None]:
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
        self._threads.clear()
        for thread_id in self._thread_locks.keys() - self._thread_lock_users.keys():
            del self._thread_locks[thread_id]

    @staticmethod
    def _validate_thread_binding(
        *,
        thread_id: str,
        recorded_sandbox: str | None,
        recorded_cwd: str | None,
        requested_sandbox: str,
        requested_cwd: str,
    ) -> None:
        norm_requested_sandbox = _normalize_sandbox(requested_sandbox)
        norm_recorded_sandbox = _normalize_sandbox(recorded_sandbox)
        if norm_recorded_sandbox is None or norm_recorded_sandbox != norm_requested_sandbox:
            raise ValueError(
                f"Cannot resume thread '{thread_id}': sandbox mismatch "
                f"(thread={norm_recorded_sandbox!r}, requested={norm_requested_sandbox!r})."
            )
        if not recorded_cwd or _norm_path_for_cmp(recorded_cwd) != _norm_path_for_cmp(requested_cwd):
            raise ValueError(
                f"Cannot resume thread '{thread_id}': cwd mismatch "
                f"(thread={recorded_cwd!r}, requested={requested_cwd!r})."
            )

    def _start_or_resume_thread(
        self,
        *,
        cwd: str,
        sandbox: str,
        model: str | None,
        reasoning_effort: str | None,
        thread_id: str | None,
    ) -> tuple[str, dict[str, Any]]:
        norm_sandbox = _normalize_sandbox(sandbox) or sandbox
        if thread_id:
            with self._state_lock:
                tracked = self._threads.get(thread_id)
            if tracked is not None:
                self._validate_thread_binding(
                    thread_id=thread_id,
                    recorded_sandbox=tracked.get("sandbox"),
                    recorded_cwd=tracked.get("cwd"),
                    requested_sandbox=norm_sandbox,
                    requested_cwd=cwd,
                )
                return thread_id, dict(tracked)

            try:
                resumed = self._request("thread/resume", {"threadId": thread_id}, timeout_sec=15.0)
            except RuntimeError as exc:
                raise RuntimeError(
                    f"Thread '{thread_id}' is not active or could not be resumed: {exc}"
                ) from exc

            raw_sb = resumed.get("sandbox")
            resumed_sandbox = _normalize_sandbox(raw_sb.get("type") if isinstance(raw_sb, dict) else raw_sb)
            resumed_cwd = resumed.get("cwd")
            self._validate_thread_binding(
                thread_id=thread_id,
                recorded_sandbox=resumed_sandbox,
                recorded_cwd=resumed_cwd,
                requested_sandbox=norm_sandbox,
                requested_cwd=cwd,
            )

            meta = {
                "thread_id": thread_id,
                "model": resumed.get("model"),
                "reasoning_effort": resumed.get("reasoningEffort"),
                "model_provider": resumed.get("modelProvider"),
                "sandbox": resumed_sandbox,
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
        new_tid = (started.get("thread") or {}).get("id")
        if not new_tid:
            raise RuntimeError("Codex thread/start did not return a thread id.")

        raw_sb = started.get("sandbox")
        started_sandbox = _normalize_sandbox(raw_sb.get("type") if isinstance(raw_sb, dict) else raw_sb) or norm_sandbox
        started_cwd = started.get("cwd") or cwd

        meta = {
            "thread_id": new_tid,
            "model": started.get("model"),
            "reasoning_effort": started.get("reasoningEffort"),
            "model_provider": started.get("modelProvider"),
            "sandbox": started_sandbox,
            "cwd": started_cwd,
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
        progress_cb: Any = None,
        milestone_cb: Any = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        if not safe_is_dir(cwd):
            raise ValueError(f"Working directory does not exist: {cwd}")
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

        with self._thread_turn_lock(tid if not thread_id else None):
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
        progress_cb: Any,
        milestone_cb: Any,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        effective_model = model or meta.get("model")
        effective_effort = reasoning_effort or meta.get("reasoning_effort")

        event_queue: Queue[dict[str, Any] | None] = Queue()
        with self._state_lock:
            self._thread_queues[tid] = event_queue
            stderr_tail = self._stderr_tail

        turn_id: str | None = None
        token_usage: dict[str, int] | None = None
        try:
            if progress_cb:
                progress_cb(tid, None, effective_model, effective_effort, "inProgress", "thread ready")
            if cancel_check and cancel_check():
                raise RuntimeError("Task was cancelled before turn start.")

            turn_params: dict[str, Any] = {
                "threadId": tid,
                "input": [{"type": "text", "text": prompt}],
            }
            if model:
                turn_params["model"] = model
            if reasoning_effort:
                turn_params["effort"] = reasoning_effort

            turn_res = self._request("turn/start", turn_params, timeout_sec=20.0)
            turn_id = (turn_res.get("turn") or {}).get("id")
            if progress_cb:
                progress_cb(tid, turn_id, effective_model, effective_effort, "inProgress", "running")
            if cancel_check and cancel_check():
                self._try_interrupt(tid, turn_id)
                raise RuntimeError("Task was cancelled.")

            final_messages: list[str] = []
            all_messages: list[str] = []
            idle_timeout = max(10.0, float(timeout_sec))
            hard_cap = max(idle_timeout * 3.0, 3600.0)
            turn_started = time.monotonic()
            last_activity = turn_started
            last_step = "running"

            while True:
                if cancel_check and cancel_check():
                    self._try_interrupt(tid, turn_id)
                    raise RuntimeError("Task was cancelled.")

                now = time.monotonic()
                idle_remaining = (last_activity + idle_timeout) - now
                hard_remaining = (turn_started + hard_cap) - now
                remaining = min(idle_remaining, hard_remaining)
                if remaining <= 0:
                    self._try_interrupt(tid, turn_id)
                    reason = (
                        f"Codex turn exceeded hard limit of {hard_cap:.0f}s"
                        if hard_remaining <= 0
                        else f"Codex turn timed out after {idle_timeout:.0f}s without progress"
                    )
                    raise RuntimeError(f"{reason} (thread_id={tid}, last_step={last_step}).")

                wait_slice = min(remaining, 0.25) if cancel_check else remaining
                try:
                    event = event_queue.get(timeout=wait_slice)
                except Empty:
                    if cancel_check and cancel_check():
                        self._try_interrupt(tid, turn_id)
                        raise RuntimeError("Task was cancelled.") from None
                    if cancel_check and wait_slice < remaining:
                        continue
                    self._try_interrupt(tid, turn_id)
                    now = time.monotonic()
                    reason = (
                        f"Codex turn exceeded hard limit of {hard_cap:.0f}s"
                        if (turn_started + hard_cap) - now <= 0
                        else f"Codex turn timed out after {idle_timeout:.0f}s without progress"
                    )
                    raise RuntimeError(f"{reason} (thread_id={tid}, last_step={last_step}).") from None

                if event is None:
                    raise self._app_server_error("Codex app-server connection closed during turn.", stderr_tail)

                method = event.get("method")
                params = event.get("params") or {}
                if turn_id and params.get("turnId", turn_id) != turn_id:
                    continue
                item = params.get("item") or {}

                if method == "thread/tokenUsage/updated":
                    last_activity = time.monotonic()
                    tu = params.get("tokenUsage") or {}
                    normalized = _normalize_token_usage(tu.get("last") or tu.get("total"))
                    if normalized is not None:
                        token_usage = normalized
                elif method in {"item/started", "item/completed"}:
                    last_activity = time.monotonic()
                    kind = item.get("type")
                    if not kind:
                        continue
                    completed = method == "item/completed"
                    item_label = _ITEM_LABELS.get(kind, kind)
                    label = f"{'Completed' if completed else 'Started'} {item_label}"
                    if completed and kind == "agentMessage":
                        text = item.get("text") or ""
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
                    turn = params.get("turn") or {}
                    if turn_id and turn.get("id") and turn.get("id") != turn_id:
                        continue
                    status = turn.get("status")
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
                            self._threads[tid]["turn_count"] = self._threads[tid].get("turn_count", 0) + 1

                    return {
                        "status": "completed",
                        "thread_id": tid,
                        "turn_id": turn.get("id") or turn_id,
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

    def _try_interrupt(self, thread_id: str, turn_id: str | None) -> None:
        if not turn_id:
            return
        try:
            self._request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout_sec=5.0)
        except RuntimeError:
            pass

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
        effective_timeout = _resolve_timeout(timeout_sec, 600.0)
        target_cwd = _normalize_and_validate_cwd(cwd) if cwd else self._get_ask_cwd()
        defaults = read_codex_defaults()
        call_id = self.telemetry.start_call(
            tool="codex_ask",
            model=model or defaults.get("default_model"),
            reasoning_effort=reasoning_effort or defaults.get("default_reasoning_effort"),
            sandbox="read-only",
            cwd=target_cwd,
            prompt=prompt,
            thread_id=thread_id,
        )
        t0 = time.monotonic()

        def _on_progress(tid: str, _turn_id: str | None, m: str | None, e: str | None, _st: str, note: str | None) -> None:
            self.telemetry.update_call(call_id, thread_id=tid, model=m, reasoning_effort=e, progress_note=note)

        try:
            with self._thread_turn_lock(thread_id):
                res = self._execute_turn(
                    prompt=prompt,
                    cwd=target_cwd,
                    sandbox="read-only",
                    model=model,
                    reasoning_effort=reasoning_effort,
                    thread_id=thread_id,
                    timeout_sec=effective_timeout,
                    progress_cb=_on_progress,
                    milestone_cb=lambda kind, label: self.telemetry.record_step(call_id, kind, label),
                )
            self.telemetry.finish_call(
                call_id,
                status="completed",
                model=res.get("model"),
                reasoning_effort=res.get("reasoning_effort"),
                sandbox=res.get("sandbox"),
                cwd=res.get("cwd"),
                thread_id=res.get("thread_id"),
                duration_ms=res.get("duration_ms", 0),
                token_usage=res.get("token_usage"),
                summary_preview=res.get("text", ""),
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
        progress_cb: Any = None,
        milestone_cb: Any = None,
        _telemetry_tool: str = "codex_run_task",
        _job_id: str | None = None,
        _cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        if sandbox not in {"read-only", "workspace-write"}:
            raise ValueError("sandbox must be 'read-only' or 'workspace-write'.")
        normalized_cwd = _normalize_and_validate_cwd(cwd)
        effective_timeout = _resolve_timeout(timeout_sec, 900.0)

        defaults = read_codex_defaults()
        call_id = self.telemetry.start_call(
            tool=_telemetry_tool,
            model=model or defaults.get("default_model"),
            reasoning_effort=reasoning_effort or defaults.get("default_reasoning_effort"),
            sandbox=sandbox,
            cwd=normalized_cwd,
            prompt=prompt,
            thread_id=thread_id,
            job_id=_job_id,
        )
        t0 = time.monotonic()

        def _combined_progress(tid: str, turn_id: str | None, m: str | None, e: str | None, st: str, note: str | None) -> None:
            self.telemetry.update_call(call_id, thread_id=tid, model=m, reasoning_effort=e, progress_note=note)
            if progress_cb:
                progress_cb(tid, turn_id, m, e, st, note)

        def _combined_milestone(kind: str, label: str) -> None:
            self.telemetry.record_step(call_id, kind, label)
            if milestone_cb:
                milestone_cb(kind, label)

        try:
            with self._thread_turn_lock(thread_id):
                before_map = get_git_status_map(normalized_cwd)
                result = self._execute_turn(
                    prompt=prompt,
                    cwd=normalized_cwd,
                    sandbox=sandbox,
                    model=model,
                    reasoning_effort=reasoning_effort,
                    thread_id=thread_id,
                    timeout_sec=effective_timeout,
                    progress_cb=_combined_progress,
                    milestone_cb=_combined_milestone,
                    cancel_check=_cancel_check,
                )
                result.update(compute_git_delta(normalized_cwd, before_map))
            self.telemetry.finish_call(
                call_id,
                status="completed",
                model=result.get("model"),
                reasoning_effort=result.get("reasoning_effort"),
                sandbox=result.get("sandbox"),
                cwd=result.get("cwd"),
                thread_id=result.get("thread_id"),
                duration_ms=result.get("duration_ms", 0),
                token_usage=result.get("token_usage"),
                summary_preview=result.get("text", ""),
                changed_files=result.get("changed_files"),
                diff_stat=result.get("diff_stat", ""),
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

    def _is_job_cancelled(self, job_id: str) -> bool:
        with self._state_lock:
            job = self._jobs.get(job_id)
            return bool(job and (job.get("cancel_requested") or job.get("status") == "cancelled"))

    def _evict_completed_jobs_locked(self) -> None:
        if len(self._jobs) < MAX_JOBS:
            return
        for old_id in list(self._jobs.keys()):
            if len(self._jobs) < MAX_JOBS:
                break
            if self._jobs[old_id].get("status") != "running":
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
        if sandbox not in {"read-only", "workspace-write"}:
            raise ValueError("sandbox must be 'read-only' or 'workspace-write'.")
        normalized_cwd = _normalize_and_validate_cwd(cwd)
        effective_timeout = _resolve_timeout(timeout_sec, 1800.0)

        defaults = read_codex_defaults()
        expected_model = model or defaults.get("default_model")
        expected_effort = reasoning_effort or defaults.get("default_reasoning_effort")
        job_id = uuid.uuid4().hex[:10]

        job: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "cancel_requested": False,
            "cwd": normalized_cwd,
            "sandbox": sandbox,
            "model": expected_model,
            "reasoning_effort": expected_effort,
            "thread_id": thread_id,
            "turn_id": None,
            "started_at": time.monotonic(),
            "progress_note": "starting",
            "steps": [],
            "result": None,
            "error": None,
        }
        with self._state_lock:
            active_count = sum(1 for existing in self._jobs.values() if existing.get("status") == "running")
            if active_count >= MAX_CONCURRENT_ASYNC_TASKS:
                raise RuntimeError(
                    f"Too many concurrent background tasks (limit {MAX_CONCURRENT_ASYNC_TASKS}). "
                    "Wait for an active task to finish or cancel one first."
                )
            self._evict_completed_jobs_locked()
            self._jobs[job_id] = job

        def _on_progress(tid: str, turn_id: str | None, m: str | None, e: str | None, st: str, note: str | None) -> None:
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
                if note and not j.get("cancel_requested"):
                    j["progress_note"] = note

        def _on_milestone(kind: str, label: str) -> None:
            with self._state_lock:
                j = self._jobs.get(job_id)
                if not j:
                    return
                steps: list[dict[str, str]] = j["steps"]
                steps.append(
                    {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), "kind": kind, "label": label}
                )
                del steps[:-12]

        def _worker() -> None:
            try:
                res = self.run_task(
                    prompt=prompt,
                    cwd=normalized_cwd,
                    model=model,
                    reasoning_effort=reasoning_effort,
                    sandbox=sandbox,
                    thread_id=thread_id,
                    timeout_sec=effective_timeout,
                    progress_cb=_on_progress,
                    milestone_cb=_on_milestone,
                    _telemetry_tool="codex_start_task",
                    _job_id=job_id,
                    _cancel_check=lambda: self._is_job_cancelled(job_id),
                )
                with self._state_lock:
                    j = self._jobs.get(job_id)
                    if j and j["status"] != "cancelled" and not j.get("cancel_requested"):
                        j["status"] = "completed"
                        j["model"] = res.get("model")
                        j["reasoning_effort"] = res.get("reasoning_effort")
                        j["thread_id"] = res.get("thread_id")
                        j["turn_id"] = res.get("turn_id")
                        j["result"] = res
            except Exception as exc:
                with self._state_lock:
                    j = self._jobs.get(job_id)
                    if j and j["status"] != "cancelled" and not j.get("cancel_requested"):
                        j["status"] = "failed"
                        j["error"] = str(exc)

        threading.Thread(target=_worker, daemon=True).start()
        return {
            "job_id": job_id,
            "status": "running",
            "model": expected_model,
            "reasoning_effort": expected_effort,
            "sandbox": sandbox,
            "thread_id": thread_id,
            "cwd": normalized_cwd,
            "progress_note": "starting",
            "steps": [],
        }

    def task_status(self, job_id: str) -> dict[str, Any]:
        with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                raise ValueError(f"Unknown job_id: {job_id}")
            snapshot = dict(job)
            snapshot["steps"] = [dict(s) for s in job.get("steps") or []]
        snapshot.pop("cancel_requested", None)
        snapshot["elapsed_ms"] = int((time.monotonic() - snapshot.pop("started_at")) * 1000)
        return snapshot

    def cancel_task(self, job_id: str) -> dict[str, Any]:
        with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                raise ValueError(f"Unknown job_id: {job_id}")
            tid = job.get("thread_id")
            turn_id = job.get("turn_id")
            if job["status"] == "running":
                job["status"] = "cancelled"
                job["cancel_requested"] = True
                job["progress_note"] = "cancelled"
        if tid and turn_id:
            self._try_interrupt(tid, turn_id)
        return self.task_status(job_id)

    def manage_threads(self, action: str, thread_id: str | None = None) -> dict[str, Any]:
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
                self._terminate_proc_locked()
                with self._state_lock:
                    cleared = len(self._threads)
                    self._clear_threads_locked()
            return {"action": "reset", "cleared_threads": cleared}

        raise ValueError("action must be one of: 'list', 'close', 'reset'.")

    def get_telemetry(self, limit: int = 50) -> dict[str, Any]:
        defaults = read_codex_defaults()
        exe_path: str | None = None
        try:
            exe_path = self.codex_exe
        except FileNotFoundError:
            exe_path = None
        snap = self.telemetry.get_snapshot(
            limit=limit,
            defaults={
                "default_model": defaults.get("default_model"),
                "default_reasoning_effort": defaults.get("default_reasoning_effort"),
                "codex_exe": exe_path,
            },
        )
        cached_quota = self.get_cached_rate_limits()
        if cached_quota is not None:
            snap["quota"] = cached_quota
        return snap

    def clear_telemetry(self) -> dict[str, Any]:
        return self.telemetry.clear()

    def _load_quota_disk_cache(self) -> None:
        try:
            if not safe_is_file(self._quota_cache_path):
                return
            data = json.loads(self._quota_cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("available"):
                age = max(0.0, time.time() - float(data.get("fetched_at") or 0))
                self._quota_cache = (time.monotonic() - age, data)
        except (OSError, ValueError):
            pass

    def _save_quota_disk_cache(self, payload: dict[str, Any]) -> None:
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
        now = time.monotonic()
        try:
            self.ensure_started()
            raw = self._request("account/rateLimits/read", {}, timeout_sec=15.0)
            rl = raw.get("rateLimits") or {}
            primary = rl.get("primary") or None
            secondary = rl.get("secondary") or None
            reset_credits = raw.get("rateLimitResetCredits") or {}

            def _fmt_window(win: dict[str, Any] | None) -> dict[str, Any] | None:
                if not isinstance(win, dict):
                    return None
                used = int(win.get("usedPercent") or 0)
                return {
                    "used_percent": max(0, min(100, used)),
                    "remaining_percent": max(0, min(100, 100 - used)),
                    "window_minutes": int(win.get("windowDurationMins") or 0),
                    "resets_at": win.get("resetsAt"),
                }

            payload: dict[str, Any] = {
                "available": bool(primary or secondary),
                "mode": "chatgpt_official",
                "ordinary_usage_allowed": bool(raw.get("ordinaryUsageAllowed", True)),
                "plan_type": rl.get("planType") or self._account.get("planType"),
                "primary": _fmt_window(primary),
                "secondary": _fmt_window(secondary),
                "reset_credits_available": int(reset_credits.get("availableCount") or 0),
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
        """Read official 5h/weekly rate limits with disk-backed SWR cache (60s fresh TTL)."""
        now = time.monotonic()
        if self._allow_api_key():
            return self.get_cached_rate_limits() or {}

        with self._state_lock:
            cached = self._quota_cache
            refreshing = self._quota_refreshing

        if not force and cached is not None:
            age = now - cached[0]
            if age < 60.0:
                return dict(cached[1])
            if not refreshing:
                with self._state_lock:
                    self._quota_refreshing = True

                def _bg_refresh() -> None:
                    try:
                        self._fetch_rate_limits_live()
                    finally:
                        with self._state_lock:
                            self._quota_refreshing = False

                threading.Thread(target=_bg_refresh, daemon=True).start()
            return dict(cached[1])

        return self._fetch_rate_limits_live()
