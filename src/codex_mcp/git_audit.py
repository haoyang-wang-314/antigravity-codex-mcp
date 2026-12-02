"""Git workspace fingerprinting and changed-file delta audit."""

from __future__ import annotations

import hashlib
from pathlib import Path
import stat
import subprocess
from typing import Any

from codex_mcp._platform import popen_kwargs, resolve_system_exe


_MAX_HASH_BYTES = 2 * 1024 * 1024
_IGNORED_RUNTIME_DIRS = frozenset({".agents-runtime"})
_FileFingerprint = tuple[int, int, str | None]
_GitStatusMap = dict[str, tuple[str, _FileFingerprint | None]]


def _is_ignored_runtime_path(path: str) -> bool:
    """Return True for per-agent runtime cache directories that should never appear in diffs."""
    normalized = path.replace("\\", "/")
    return any(part in _IGNORED_RUNTIME_DIRS for part in normalized.split("/"))


def _run_git(
    cwd: str,
    args: list[str],
    timeout_sec: float = 10.0,
    *,
    input_data: str | None = None,
) -> subprocess.CompletedProcess[str] | None:
    git_exe = resolve_system_exe("git")
    if not git_exe:
        return None
    try:
        return subprocess.run(
            [git_exe, "-C", cwd, *args],
            input=input_data,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
            **popen_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _file_fingerprint(path: Path) -> _FileFingerprint | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISDIR(info.st_mode):
        return None

    digest = None
    if stat.S_ISREG(info.st_mode) and info.st_size <= _MAX_HASH_BYTES:
        try:
            with path.open("rb") as stream:
                content = stream.read(_MAX_HASH_BYTES + 1)
            if len(content) <= _MAX_HASH_BYTES:
                digest = hashlib.sha1(content, usedforsecurity=False).hexdigest()
        except OSError:
            pass
    return info.st_mtime_ns, info.st_size, digest


def _git_root(cwd: str) -> str | None:
    probe = _run_git(cwd, ["rev-parse", "--show-toplevel"])
    return probe.stdout.rstrip("\r\n") if probe and probe.returncode == 0 else None


def get_git_status_map(cwd: str) -> _GitStatusMap | None:
    """Snapshot repo-relative dirty paths with their status and file fingerprint."""
    root = _git_root(cwd)
    if root is None:
        return None
    status_proc = _run_git(root, ["status", "--porcelain", "-uall", "-z"])
    if status_proc is None or status_proc.returncode != 0:
        return None

    result: _GitStatusMap = {}
    entries = iter(status_proc.stdout.split("\0"))
    for line in entries:
        if len(line) < 4:
            continue
        code = line[:2]
        path = line[3:]
        if "R" in code or "C" in code:
            next(entries, None)
        if _is_ignored_runtime_path(path):
            continue
        result[path] = (code, _file_fingerprint(Path(root) / path))
    return result


def _chunk_paths(paths: list[str], *, max_chars: int = 6000) -> list[list[str]]:
    chunks: list[list[str]] = []
    current: list[str] = []
    current_chars = 0
    for path in paths:
        cost = len(path) + 4
        if current and current_chars + cost > max_chars:
            chunks.append(current)
            current = [path]
            current_chars = cost
        else:
            current.append(path)
            current_chars += cost
    if current:
        chunks.append(current)
    return chunks


def compute_git_delta(
    cwd: str,
    before_map: _GitStatusMap | dict[str, str] | None,
) -> dict[str, Any]:
    """Compare git status before and after a task to report changed files and diff stats."""
    if before_map is None:
        return {"is_git_repo": False, "changed_files": [], "diff_stat": ""}

    after_map = get_git_status_map(cwd)
    if after_map is None:
        return {"is_git_repo": False, "changed_files": [], "diff_stat": ""}

    changed_files: list[dict[str, str]] = []
    for path, after_status in sorted(after_map.items()):
        if _is_ignored_runtime_path(path):
            continue
        after_code, _ = after_status
        previous = before_map.get(path)
        if previous != (after_code if isinstance(previous, str) else after_status):
            changed_files.append({"path": path, "status": after_code.strip() or after_code})

    for path in sorted(before_map):
        if _is_ignored_runtime_path(path):
            continue
        if path not in after_map:
            changed_files.append({"path": path, "status": "reverted_or_committed"})

    changed_paths = [item["path"] for item in changed_files if item["status"] != "??"]
    root = _git_root(cwd) if changed_paths else None
    diff_parts: list[str] = []
    if root:
        for chunk in _chunk_paths(changed_paths):
            diff_proc = _run_git(root, ["--literal-pathspecs", "diff", "--stat", "--", *chunk])
            if diff_proc and diff_proc.returncode == 0 and diff_proc.stdout.strip():
                diff_parts.append(diff_proc.stdout.strip())
    diff_stat = "\n".join(diff_parts)

    return {
        "is_git_repo": True,
        "changed_files": changed_files,
        "diff_stat": diff_stat,
    }
