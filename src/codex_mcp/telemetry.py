"""线程安全且进程安全的本地 JSONL 遥测存储模块（内置敏感凭据脱敏）。"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, NotRequired, TypedDict, cast

from codex_mcp._platform import atomic_write_text, file_lock, resolve_default_data_dir

# 常见密钥、令牌、私钥与 URL 凭据的正则脱敏规则集合
_SECRET_ASSIGNMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET_KEY|ACCESS_KEY|AUTH_TOKEN|ACCESS_TOKEN|"
    r"REFRESH_TOKEN|PRIVATE_KEY|PASSWORD|PASSWD|SECRET|TOKEN))\s*([=:])\s*"
    r"""(['"]?)([^\s'"`]{6,})\3"""
)

_SECRET_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[REDACTED PRIVATE KEY]",
    ),
    (re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16,}\b"), "[REDACTED]"),
    (re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._\-+/=]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"(https?://[^:\s/@]+:)([^@\s/]+)(@)"), r"\1[REDACTED]\3"),
    (_SECRET_ASSIGNMENT_RE, r"\1\2\3[REDACTED]\3"),
)


class TokenUsage(TypedDict):
    """标准化后的 Token 消耗统计结构。"""

    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    reasoning_output_tokens: int
    total_tokens: int


class StepEntry(TypedDict):
    """单条任务执行步骤的时间线记录。"""

    ts: str
    kind: str
    label: str


class DailyBucket(TypedDict):
    """按自然日聚合的调用量、Token 消耗与失败次数统计桶。"""

    date: str
    label: str
    calls: int
    tokens: int
    failed: int


class ModelStatsBucket(TypedDict):
    """按模型维度聚合的调用统计、耗时与推理强度分布。"""

    model: str
    calls: int
    completed: int
    failed: int
    total_tokens: int
    total_duration_ms: int
    efforts: dict[str, int]
    avg_duration_ms: int


class TelemetryStats(TypedDict):
    """遥测快照中的全局聚合统计指标。"""

    today_calls: int
    total_calls: int
    success_count: int
    failed_count: int
    avg_duration_ms: int
    p95_duration_ms: int
    daily_7d: list[DailyBucket]
    total_tokens: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    reasoning_output_tokens: int
    cache_hit_rate: float
    by_model: list[ModelStatsBucket]


class TelemetrySnapshot(TypedDict):
    """供 UI 仪表盘与状态工具使用的完整遥测快照。"""

    active_calls: list[dict[str, Any]]
    stats: TelemetryStats
    history: list[dict[str, Any]]
    defaults: Mapping[str, Any]


class TelemetryClearResult(TypedDict):
    """清空遥测历史记录的结果。"""

    cleared: bool
    error: NotRequired[str]


def _read_jsonl_lines(path: Path) -> list[str]:
    """以 `newline=""` 严格按物理换行符 LF 切分 JSONL 记录，保留 U+2028/U+2029 与裸 CR。"""
    with path.open("r", encoding="utf-8", errors="ignore", newline="") as fh:
        text = fh.read()
    if not text:
        return []
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def _coerce_int(value: Any, default: int = 0) -> int:
    """安全将任意 JSON 值转换为整数，异常时返回默认值。"""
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


def redact_secrets(text: str | None) -> str:
    """对文本中的常见 API Key、令牌、私钥、Basic 认证 URL 及密钥赋值进行脱敏替换。"""
    if not text:
        return ""
    result = text
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def normalize_token_usage(raw: Mapping[str, Any] | None) -> TokenUsage | None:
    """将 Codex 上报的驼峰或蛇形 Token 统计字段统一规范化为 `TokenUsage` 结构。"""
    if not isinstance(raw, Mapping):
        return None
    input_tokens = _coerce_int(raw.get("inputTokens") or raw.get("input_tokens"))
    cached_tokens = _coerce_int(raw.get("cachedInputTokens") or raw.get("cached_input_tokens"))
    output_tokens = _coerce_int(raw.get("outputTokens") or raw.get("output_tokens"))
    reasoning_tokens = _coerce_int(raw.get("reasoningOutputTokens") or raw.get("reasoning_output_tokens"))
    total_tokens = _coerce_int(raw.get("totalTokens") or raw.get("total_tokens")) or (input_tokens + output_tokens)
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_tokens,
        "output_tokens": output_tokens,
        "reasoning_output_tokens": reasoning_tokens,
        "total_tokens": total_tokens,
    }


# 保留下划线别名以兼容历史调用方与单元测试
_normalize_token_usage = normalize_token_usage


class TelemetryStore:
    """线程安全且多进程安全的实时调用跟踪器与本地 JSONL 历史遥测存储。"""

    # 历史记录裁剪后保留的最大条目数
    MAX_RECORDS: Final[int] = 2000
    # 当文件行数超过此阈值时触发原子裁剪，避免频繁重写磁盘
    TRIM_THRESHOLD: Final[int] = 2200

    def __init__(self, path: Path | None = None, *, data_dir: Path | str | None = None) -> None:
        """初始化遥测存储路径、跨进程文件锁路径及内存读写缓存。"""
        env_path = os.environ.get("CODEX_TELEMETRY_FILE", "").strip()
        if path is not None:
            resolved_path = Path(path)
        elif env_path:
            resolved_path = Path(env_path).expanduser()
        else:
            resolved_path = resolve_default_data_dir(data_dir) / "codex-mcp-telemetry.jsonl"

        self.path: Path = resolved_path
        self.data_dir: Path = self.path.parent
        self._lock_path: Path = self.path.with_name(f"{self.path.name}.lock")
        self._lock: threading.Lock = threading.Lock()
        self._active: dict[str, dict[str, Any]] = {}
        # 基于 (mtime_ns, size) 缓存已解析的 JSONL 记录，减少重复读取开销
        self._cached_sig: tuple[int, int] | None = None
        self._cached_records: list[dict[str, Any]] = []

    def start_call(
        self,
        *,
        tool: str,
        model: str | None,
        reasoning_effort: str | None,
        sandbox: str,
        cwd: str,
        prompt: str,
        thread_id: str | None = None,
        job_id: str | None = None,
    ) -> str:
        """登记一条新的运行中调用记录，并返回生成的短 `call_id`。"""
        call_id = uuid.uuid4().hex[:12]
        now_dt = datetime.now().astimezone()
        steps: list[StepEntry] = []
        entry: dict[str, Any] = {
            "call_id": call_id,
            "job_id": job_id,
            "tool": tool,
            "status": "running",
            "timestamp": now_dt.isoformat(timespec="seconds"),
            "started_mono": time.monotonic(),
            "model": model,
            "reasoning_effort": reasoning_effort,
            "sandbox": sandbox,
            "cwd": cwd,
            "thread_id": thread_id,
            "prompt_preview": redact_secrets(prompt or "")[:240],
            "progress_note": "initializing",
            "steps": steps,
        }
        with self._lock:
            self._active[call_id] = entry
        return call_id

    def update_call(self, call_id: str, **fields: Any) -> None:
        """增量更新运行中调用的元数据字段（对 `progress_note` 自动执行脱敏）。"""
        with self._lock:
            entry = self._active.get(call_id)
            if not entry:
                return
            for key, value in fields.items():
                if value is not None:
                    entry[key] = redact_secrets(value) if key == "progress_note" and isinstance(value, str) else value

    def record_step(self, call_id: str, kind: str, label: str) -> None:
        """为指定运行中调用追加一条执行步骤，并仅保留最近 12 条。"""
        safe_label = redact_secrets(label)
        with self._lock:
            entry = self._active.get(call_id)
            if entry is None:
                return
            steps = cast(list[StepEntry], entry["steps"])
            steps.append(
                {
                    "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "kind": kind,
                    "label": safe_label,
                }
            )
            del steps[:-12]
            entry["progress_note"] = safe_label

    def finish_call(
        self,
        call_id: str,
        *,
        status: str,
        model: str | None = None,
        reasoning_effort: str | None = None,
        sandbox: str | None = None,
        cwd: str | None = None,
        thread_id: str | None = None,
        duration_ms: int = 0,
        token_usage: TokenUsage | Mapping[str, int] | None = None,
        summary_preview: str = "",
        changed_files: Sequence[Mapping[str, Any]] | None = None,
        diff_stat: str = "",
        error: str | None = None,
    ) -> dict[str, Any]:
        """结束指定调用，将其从活跃表移出并脱敏持久化到 JSONL 历史文件。"""
        now_dt = datetime.now().astimezone()
        with self._lock:
            active: dict[str, Any] = self._active.pop(call_id, None) or {}
            raw_steps = active.get("steps")
            copied_steps: list[dict[str, Any]] = []
            if isinstance(raw_steps, list):
                for step in cast(list[Any], raw_steps)[-8:]:
                    if isinstance(step, Mapping):
                        copied_steps.append(dict(cast(Mapping[str, Any], step)))

            normalized_files: list[dict[str, Any]] = [dict(item) for item in (changed_files or [])]
            record: dict[str, Any] = {
                "call_id": call_id,
                "job_id": active.get("job_id"),
                "timestamp": active.get("timestamp") or now_dt.isoformat(timespec="seconds"),
                "date": now_dt.strftime("%Y-%m-%d"),
                "tool": active.get("tool") or "codex_ask",
                "status": status,
                "model": model or active.get("model") or "unknown",
                "reasoning_effort": reasoning_effort or active.get("reasoning_effort") or "unknown",
                "sandbox": sandbox or active.get("sandbox") or "unknown",
                "cwd": cwd or active.get("cwd") or "",
                "thread_id": thread_id or active.get("thread_id"),
                "duration_ms": int(duration_ms),
                "token_usage": dict(token_usage) if token_usage is not None else None,
                "prompt_preview": active.get("prompt_preview") or "",
                "summary_preview": redact_secrets(summary_preview or "")[:600],
                "steps": copied_steps,
                "changed_files": normalized_files,
                "diff_stat": redact_secrets(diff_stat or "")[:1500],
                "error": redact_secrets(error)[:2000] if error else None,
            }
            self._append_record_locked(record)
        return record

    def _invalidate_cache_locked(self) -> None:
        """在持有内存锁的情况下清空历史记录缓存。"""
        self._cached_sig = None
        self._cached_records = []

    def _append_record_locked(self, record: dict[str, Any]) -> None:
        """在跨进程文件锁保护下追加单条 JSONL 记录，超限时原子裁剪旧日志。"""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with file_lock(self._lock_path):
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                if os.name == "posix":
                    try:
                        os.chmod(self.path, 0o600)
                    except OSError:
                        pass
                lines = _read_jsonl_lines(self.path)
                if len(lines) > self.TRIM_THRESHOLD:
                    trimmed = lines[-self.MAX_RECORDS :]
                    atomic_write_text(self.path, "\n".join(trimmed) + "\n", private=True)
            self._invalidate_cache_locked()
        except OSError as exc:
            try:
                sys.stderr.write(f"[codex-mcp] telemetry persistence failed: {exc}\n")
            except OSError:
                pass

    def _read_records_locked(self) -> list[dict[str, Any]]:
        """读取并解析历史 JSONL 文件；若文件未变化则直接返回内存缓存副本。"""
        try:
            info = self.path.stat()
        except OSError:
            self._invalidate_cache_locked()
            return []

        sig = (info.st_mtime_ns, info.st_size)
        if self._cached_sig == sig:
            return list(self._cached_records)

        records: list[dict[str, Any]] = []
        try:
            for line in _read_jsonl_lines(self.path):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    item: Any = json.loads(stripped)
                    if isinstance(item, dict):
                        records.append(cast(dict[str, Any], item))
                except ValueError:
                    continue
        except OSError:
            return []

        self._cached_sig = sig
        self._cached_records = records
        return list(records)

    def get_snapshot(
        self,
        *,
        limit: int = 50,
        defaults: Mapping[str, Any] | None = None,
    ) -> TelemetrySnapshot:
        """汇总当前活跃调用、近 7 天趋势、模型分布与历史调用列表，返回完整遥测快照。"""
        today = datetime.now().astimezone().date()
        today_str = today.isoformat()
        daily: dict[str, DailyBucket] = {}
        for offset in range(6, -1, -1):
            day = today - timedelta(days=offset)
            day_str = day.isoformat()
            daily[day_str] = {
                "date": day_str,
                "label": day.strftime("%m-%d"),
                "calls": 0,
                "tokens": 0,
                "failed": 0,
            }

        with self._lock:
            now_mono = time.monotonic()
            active_calls: list[dict[str, Any]] = []
            for entry in self._active.values():
                snap = dict(entry)
                raw_steps = entry.get("steps")
                snap["steps"] = (
                    [
                        dict(cast(Mapping[str, Any], step))
                        for step in cast(list[Any], raw_steps)
                        if isinstance(step, Mapping)
                    ]
                    if isinstance(raw_steps, list)
                    else []
                )
                started_raw = snap.pop("started_mono", now_mono)
                started = float(started_raw) if isinstance(started_raw, (int, float)) else now_mono
                snap["elapsed_ms"] = max(0, int((now_mono - started) * 1000))
                active_calls.append(snap)
            records = self._read_records_locked()

        active_calls.sort(key=lambda item: _coerce_int(item.get("elapsed_ms")), reverse=True)

        total_calls = len(records)
        success_count = 0
        failed_count = 0
        total_duration_ms = 0
        total_tokens = 0
        input_tokens = 0
        cached_input_tokens = 0
        output_tokens = 0
        reasoning_output_tokens = 0
        model_buckets: dict[str, ModelStatsBucket] = {}
        durations: list[int] = []

        for rec in records:
            completed = rec.get("status") == "completed"
            if completed:
                success_count += 1
            else:
                failed_count += 1
            dur = _coerce_int(rec.get("duration_ms"))
            total_duration_ms += dur
            durations.append(dur)

            raw_tu = rec.get("token_usage")
            tu: dict[str, Any] = cast(dict[str, Any], raw_tu) if isinstance(raw_tu, dict) else {}
            t_tok = _coerce_int(tu.get("total_tokens"))
            rec_date = rec.get("date")
            day_bucket = daily.get(rec_date) if isinstance(rec_date, str) else None
            if day_bucket is not None:
                day_bucket["calls"] += 1
                day_bucket["tokens"] += t_tok
                day_bucket["failed"] += int(not completed)

            i_tok = _coerce_int(tu.get("input_tokens"))
            c_tok = _coerce_int(tu.get("cached_input_tokens"))
            o_tok = _coerce_int(tu.get("output_tokens"))
            r_tok = _coerce_int(tu.get("reasoning_output_tokens"))
            total_tokens += t_tok
            input_tokens += i_tok
            cached_input_tokens += c_tok
            output_tokens += o_tok
            reasoning_output_tokens += r_tok

            raw_model = rec.get("model")
            m_name = raw_model if isinstance(raw_model, str) and raw_model else "unknown"
            bucket = model_buckets.setdefault(
                m_name,
                {
                    "model": m_name,
                    "calls": 0,
                    "completed": 0,
                    "failed": 0,
                    "total_tokens": 0,
                    "total_duration_ms": 0,
                    "efforts": {},
                    "avg_duration_ms": 0,
                },
            )
            bucket["calls"] += 1
            if completed:
                bucket["completed"] += 1
            else:
                bucket["failed"] += 1
            bucket["total_tokens"] += t_tok
            bucket["total_duration_ms"] += dur
            raw_eff = rec.get("reasoning_effort")
            eff = raw_eff if isinstance(raw_eff, str) and raw_eff else "unknown"
            bucket["efforts"][eff] = bucket["efforts"].get(eff, 0) + 1

        by_model = sorted(model_buckets.values(), key=lambda b: (b["calls"], b["total_tokens"]), reverse=True)
        for bucket in by_model:
            bucket["avg_duration_ms"] = int(bucket["total_duration_ms"] / bucket["calls"]) if bucket["calls"] else 0

        cache_hit_rate = round((cached_input_tokens / input_tokens) * 100, 1) if input_tokens > 0 else 0.0
        avg_duration_ms = int(total_duration_ms / total_calls) if total_calls else 0
        p95_duration_ms = sorted(durations)[math.ceil(0.95 * total_calls) - 1] if durations else 0
        history = list(reversed(records[-max(1, min(int(limit), 200)) :]))

        return {
            "active_calls": active_calls,
            "stats": {
                "today_calls": daily[today_str]["calls"],
                "total_calls": total_calls,
                "success_count": success_count,
                "failed_count": failed_count,
                "avg_duration_ms": avg_duration_ms,
                "p95_duration_ms": p95_duration_ms,
                "daily_7d": list(daily.values()),
                "total_tokens": total_tokens,
                "input_tokens": input_tokens,
                "cached_input_tokens": cached_input_tokens,
                "output_tokens": output_tokens,
                "reasoning_output_tokens": reasoning_output_tokens,
                "cache_hit_rate": cache_hit_rate,
                "by_model": by_model,
            },
            "history": history,
            "defaults": dict(defaults) if defaults is not None else {},
        }

    def clear(self) -> TelemetryClearResult:
        """在文件锁保护下清空本地历史遥测记录文件；使用 `stat()` 区分文件不存在与权限失败。"""
        with self._lock:
            try:
                with file_lock(self._lock_path):
                    try:
                        self.path.stat()
                    except FileNotFoundError:
                        exists = False
                    else:
                        exists = True
                    if exists:
                        atomic_write_text(self.path, "", private=True)
            except OSError as exc:
                return {"cleared": False, "error": f"Failed to clear telemetry history: {exc}"}
            self._invalidate_cache_locked()
        return {"cleared": True}
