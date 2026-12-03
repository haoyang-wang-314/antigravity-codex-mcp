"""Git 工作区文件指纹快照与任务前后变更审计模块。"""

from __future__ import annotations

import hashlib
import re
import stat
import subprocess
from pathlib import Path
from typing import TypedDict

from codex_mcp._platform import popen_kwargs, resolve_system_exe

# 超过 2 MiB 的文件仅记录 mtime 与大小，跳过 SHA-1 内容摘要以控制审计开销
_MAX_HASH_BYTES: int = 2 * 1024 * 1024
# 永远不应出现在任务变更列表中的各 Agent 独立隔离缓存目录（如 .codex_runtime/、.agy_runtime/）
_IGNORED_RUNTIME_DIR_RE: re.Pattern[str] = re.compile(r"^\.[A-Za-z0-9][A-Za-z0-9_-]*_runtime$")

# 文件指纹三元组：(修改时间纳秒, 文件字节数, 可选的 SHA-1 十六进制摘要)
_FileFingerprint = tuple[int, int, str | None]
# Git 脏文件快照映射：仓库相对路径 -> (两字符状态码, 文件指纹)
_GitStatusMap = dict[str, tuple[str, _FileFingerprint | None]]


class ChangedFileEntry(TypedDict):
    """单个发生变更的文件记录。"""

    path: str
    status: str


class GitDeltaResult(TypedDict):
    """任务执行前后的 Git 变更对比结果。"""

    is_git_repo: bool
    changed_files: list[ChangedFileEntry]
    diff_stat: str


def _is_ignored_runtime_path(path: str) -> bool:
    """判断路径是否位于各 Agent 独立运行时缓存目录（`.*_runtime/`）下；命中时应从差异报告中忽略。"""
    normalized = path.replace("\\", "/")
    return any(_IGNORED_RUNTIME_DIR_RE.fullmatch(part) is not None for part in normalized.split("/"))


def _run_git(
    cwd: str,
    args: list[str],
    timeout_sec: float = 10.0,
    *,
    input_data: str | None = None,
) -> subprocess.CompletedProcess[str] | None:
    """在指定目录执行 git 子命令，失败或超时时返回 `None`。"""
    git_exe = resolve_system_exe("git")
    if not git_exe:
        return None
    # Windows stdio MCP 服务主线程会持续阻塞读取父进程 stdin 管道；
    # 若不显式传入 stdin=DEVNULL，MSYS2 git.exe 会继承父进程 stdin 句柄并在内核态互锁挂起
    cmd = [git_exe, "-C", cwd, *args]
    platform_kwargs = popen_kwargs()
    try:
        if input_data is None:
            return subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                check=False,
                **platform_kwargs,
            )
        return subprocess.run(
            cmd,
            input=input_data,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
            **platform_kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _file_fingerprint(path: Path) -> _FileFingerprint | None:
    """计算单个文件的轻量指纹（mtime_ns、字节数及小文件的 SHA-1 摘要）。"""
    try:
        info = path.lstat()
    except OSError:
        return None
    # 目录节点不参与文件级指纹计算
    if stat.S_ISDIR(info.st_mode):
        return None

    digest: str | None = None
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
    """查询指定工作目录所属的 Git 仓库根目录；若不在仓库内则返回 `None`。"""
    probe = _run_git(cwd, ["rev-parse", "--show-toplevel"])
    return probe.stdout.rstrip("\r\n") if probe and probe.returncode == 0 else None


def get_git_status_map(cwd: str) -> _GitStatusMap | None:
    """抓取仓库当前所有脏文件的相对路径、Git 状态码与内容指纹快照。"""
    root = _git_root(cwd)
    if root is None:
        return None
    # 使用 -z 与 -uall 确保中文/空格路径不被转义，且展开未跟踪目录中的每个文件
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
        # 重命名（R）或复制（C）条目在 -z 输出中会紧跟一条旧路径，需要消费跳过
        if "R" in code or "C" in code:
            next(entries, None)
        if _is_ignored_runtime_path(path):
            continue
        result[path] = (code, _file_fingerprint(Path(root) / path))
    return result


def _chunk_paths(paths: list[str], *, max_chars: int = 6000) -> list[list[str]]:
    """按命令行长度上限对路径列表分批，防止 Windows 下命令行过长触发执行错误。"""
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
) -> GitDeltaResult:
    """对比任务执行前后的 Git 状态快照，输出实际变动文件列表与 `git diff --stat` 摘要。"""
    if before_map is None:
        return {"is_git_repo": False, "changed_files": [], "diff_stat": ""}

    after_map = get_git_status_map(cwd)
    if after_map is None:
        return {"is_git_repo": False, "changed_files": [], "diff_stat": ""}

    changed_files: list[ChangedFileEntry] = []
    # 检测新增、修改、或内容指纹发生变化的脏文件
    for path, after_status in sorted(after_map.items()):
        if _is_ignored_runtime_path(path):
            continue
        after_code, _ = after_status
        previous = before_map.get(path)
        if previous != (after_code if isinstance(previous, str) else after_status):
            changed_files.append({"path": path, "status": after_code.strip() or after_code})

    # 检测任务前为脏但任务后恢复干净（被还原或已提交）的文件
    for path in sorted(before_map):
        if _is_ignored_runtime_path(path):
            continue
        if path not in after_map:
            changed_files.append({"path": path, "status": "reverted_or_committed"})

    # 仅对受 Git 跟踪的文件运行 diff --stat（排除未跟踪的 ?? 文件）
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
