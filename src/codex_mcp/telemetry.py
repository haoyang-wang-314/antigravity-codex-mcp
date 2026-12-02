"""Thread-safe and process-safe local JSONL telemetry store with secret redaction."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
import uuid

from codex_mcp._platform import atomic_write_text, file_lock, resolve_default_data_dir, safe_is_file


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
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
    (
        re.compile(
            r"""(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET_KEY|ACCESS_KEY|AUTH_TOKEN|ACCESS_TOKEN|REFRESH_TOKEN|PRIVATE_KEY|PASSWORD|PASSWD|SECRET|TOKEN))\s*([=:])\s*(['"]?)([^\s'"`]{6,})\3"""
        ),
        r"\1\2\3[REDACTED]\3",
    ),
)


def redact_secrets(text: str | None) -> str:
    """Redact common API keys, tokens, credentials, and secret assignments from text."""
    if not text:
        return ""
    result = text
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def _normalize_token_usage(raw: dict[str, Any] | None) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    input_tokens = int(raw.get("inputTokens") or raw.get("input_tokens") or 0)
    cached_tokens = int(raw.get("cachedInputTokens") or raw.get("cached_input_tokens") or 0)
    output_tokens = int(raw.get("outputTokens") or raw.get("output_tokens") or 0)
    reasoning_tokens = int(raw.get("reasoningOutputTokens") or raw.get("reasoning_output_tokens") or 0)
    total_tokens = int(raw.get("totalTokens") or raw.get("total_tokens") or (input_tokens + output_tokens))
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_tokens,
        "output_tokens": output_tokens,
        "reasoning_output_tokens": reasoning_tokens,
        "total_tokens": total_tokens,
    }


class TelemetryStore:
    """Thread-safe and process-safe active call tracker and persistent local JSONL call history store."""

    MAX_RECORDS = 2000
    TRIM_THRESHOLD = 2200

    def __init__(self, path: Path | None = None, *, data_dir: Path | str | None = None) -> None:
        env_path = os.environ.get("CODEX_TELEMETRY_FILE", "").strip()
        if path is not None:
            resolved_path = Path(path)
        elif env_path:
            resolved_path = Path(env_path).expanduser()
        else:
            resolved_path = resolve_default_data_dir(data_dir) / "codex-mcp-telemetry.jsonl"

        self.path = resolved_path
        self.data_dir = self.path.parent
        self._lock_path = self.path.with_name(f"{self.path.name}.lock")
        self._lock = threading.Lock()
        self._active: dict[str, dict[str, Any]] = {}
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
        call_id = uuid.uuid4().hex[:12]
        now_dt = datetime.now().astimezone()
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
            "steps": [],
        }
        with self._lock:
            self._active[call_id] = entry
        return call_id

    def update_call(self, call_id: str, **fields: Any) -> None:
        with self._lock:
            entry = self._active.get(call_id)
            if not entry:
                return
            for k, v in fields.items():
                if v is not None:
                    entry[k] = redact_secrets(v) if k == "progress_note" and isinstance(v, str) else v

    def record_step(self, call_id: str, kind: str, label: str) -> None:
        safe_label = redact_secrets(label)
        with self._lock:
            entry = self._active.get(call_id)
            if entry is None:
                return
            steps: list[dict[str, str]] = entry["steps"]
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
        token_usage: dict[str, int] | None = None,
        summary_preview: str = "",
        changed_files: list[dict[str, str]] | None = None,
        diff_stat: str = "",
        error: str | None = None,
    ) -> dict[str, Any]:
        now_dt = datetime.now().astimezone()
        with self._lock:
            active = self._active.pop(call_id, None) or {}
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
                "token_usage": token_usage,
                "prompt_preview": active.get("prompt_preview") or "",
                "summary_preview": redact_secrets(summary_preview or "")[:600],
                "steps": [dict(step) for step in (active.get("steps") or [])[-8:]],
                "changed_files": list(changed_files or []),
                "diff_stat": redact_secrets(diff_stat or "")[:1500],
                "error": redact_secrets(error)[:2000] if error else None,
            }
            self._append_record_locked(record)
        return record

    def _invalidate_cache_locked(self) -> None:
        self._cached_sig = None
        self._cached_records = []

    def _append_record_locked(self, record: dict[str, Any]) -> None:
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
                lines = self.path.read_text(encoding="utf-8", errors="ignore").splitlines()
                if len(lines) > self.TRIM_THRESHOLD:
                    trimmed = lines[-self.MAX_RECORDS :]
                    atomic_write_text(self.path, "\n".join(trimmed) + "\n", private=True)
            self._invalidate_cache_locked()
        except OSError:
            pass

    def _read_records_locked(self) -> list[dict[str, Any]]:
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
            for line in self.path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        records.append(item)
                except ValueError:
                    continue
        except OSError:
            return []

        self._cached_sig = sig
        self._cached_records = records
        return list(records)

    def get_snapshot(self, *, limit: int = 50, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
        today = datetime.now().astimezone().date()
        today_str = today.isoformat()
        daily = {}
        for offset in range(6, -1, -1):
            day = today - timedelta(days=offset)
            day_str = day.isoformat()
            daily[day_str] = {"date": day_str, "label": day.strftime("%m-%d"), "calls": 0, "tokens": 0, "failed": 0}
        with self._lock:
            now_mono = time.monotonic()
            active_calls: list[dict[str, Any]] = []
            for entry in self._active.values():
                snap = dict(entry)
                snap["steps"] = [dict(step) for step in entry["steps"]]
                started = snap.pop("started_mono", now_mono)
                snap["elapsed_ms"] = max(0, int((now_mono - started) * 1000))
                active_calls.append(snap)
            records = self._read_records_locked()

        active_calls.sort(key=lambda x: x.get("elapsed_ms", 0), reverse=True)

        total_calls = len(records)
        success_count = 0
        failed_count = 0
        total_duration_ms = 0
        total_tokens = 0
        input_tokens = 0
        cached_input_tokens = 0
        output_tokens = 0
        reasoning_output_tokens = 0
        model_buckets: dict[str, dict[str, Any]] = {}
        durations: list[int] = []

        for rec in records:
            completed = rec.get("status") == "completed"
            if completed:
                success_count += 1
            else:
                failed_count += 1
            dur = int(rec.get("duration_ms") or 0)
            total_duration_ms += dur
            durations.append(dur)
            tu = rec.get("token_usage") or {}
            t_tok = int(tu.get("total_tokens") or 0)
            day_bucket = daily.get(rec.get("date"))
            if day_bucket is not None:
                day_bucket["calls"] += 1
                day_bucket["tokens"] += t_tok
                day_bucket["failed"] += int(not completed)
            i_tok = int(tu.get("input_tokens") or 0)
            c_tok = int(tu.get("cached_input_tokens") or 0)
            o_tok = int(tu.get("output_tokens") or 0)
            r_tok = int(tu.get("reasoning_output_tokens") or 0)
            total_tokens += t_tok
            input_tokens += i_tok
            cached_input_tokens += c_tok
            output_tokens += o_tok
            reasoning_output_tokens += r_tok

            m_name = rec.get("model") or "unknown"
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
                },
            )
            bucket["calls"] += 1
            if completed:
                bucket["completed"] += 1
            else:
                bucket["failed"] += 1
            bucket["total_tokens"] += t_tok
            bucket["total_duration_ms"] += dur
            eff = rec.get("reasoning_effort") or "unknown"
            bucket["efforts"][eff] = bucket["efforts"].get(eff, 0) + 1

        by_model = sorted(model_buckets.values(), key=lambda b: (b["calls"], b["total_tokens"]), reverse=True)
        for b in by_model:
            b["avg_duration_ms"] = int(b["total_duration_ms"] / b["calls"]) if b["calls"] else 0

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
            "defaults": defaults or {},
        }

    def clear(self) -> dict[str, Any]:
        with self._lock:
            try:
                with file_lock(self._lock_path):
                    if safe_is_file(self.path):
                        atomic_write_text(self.path, "", private=True)
            except OSError:
                pass
            self._invalidate_cache_locked()
        return {"cleared": True}
