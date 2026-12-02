"""Git 工作区文件指纹快照与任务前后变更审计模块。"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any, Final, TypedDict

from codex_mcp._platform import popen_kwargs, resolve_system_exe

# 超过 2 MiB 的文件仅记录 mtime 与大小，跳过 SHA-1 内容摘要以控制审计开销
_MAX_HASH_BYTES: int = 2 * 1024 * 1024
# 永远不应出现在任务变更列表中的代理隔离缓存目录
_IGNORED_RUNTIME_DIRS: frozenset[str] = frozenset({".agents-runtime"})
# 合法 Git 提交对象哈希（SHA-1 40 位或 SHA-256 64 位）与 Git 规范空树哈希
_GIT_OID_RE: Final[re.Pattern[str]] = re.compile(r"[0-9a-fA-F]{40,64}")
_EMPTY_TREE_OID: Final[str] = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
# 可能在 status/diff 期间触发宿主外部命令的 Git 配置键匹配规则（支持含点且区分大小写的子节名）
_DANGEROUS_CONFIG_KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:filter\..+\.(?:clean|smudge|process)|diff\..+\.(?:command|textconv)|core\.sshCommand)$",
    re.IGNORECASE,
)
# 禁用仓库级外部命令钩子与可选索引写入，降低宿主执行 Git 审计的攻击面
_SAFE_GIT_PREFIX: Final[tuple[str, ...]] = (
    "--no-optional-locks",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.untrackedCache=false",
    "-c",
    "core.attributesFile=",
    "-c",
    "core.hooksPath=",
    "-c",
    "diff.external=",
    "-c",
    "core.pager=cat",
    "-c",
    "protocol.ext.allow=never",
)

# 文件指纹三元组：(修改时间纳秒, 文件字节数, 可选的 SHA-1 十六进制摘要)
_FileFingerprint = tuple[int, int, str | None]
# Git 脏文件快照映射：工作区相对路径 -> (两字符状态码, 文件指纹)
_GitStatusMap = dict[str, tuple[str, _FileFingerprint | None]]


class _GitSnapshot(dict[str, tuple[str, _FileFingerprint | None]]):
    """兼容 dict 接口的 Git 快照对象，附加记录基线 HEAD、目录前缀、索引 OID 与审计可用性。"""

    def __init__(
        self,
        *,
        head_oid: str | None = None,
        cwd_prefix: str = "",
        index_oids: dict[str, str] | None = None,
        audit_unavailable: str | None = None,
    ) -> None:
        super().__init__()
        self.head_oid: str | None = head_oid
        self.cwd_prefix: str = cwd_prefix
        self.index_oids: dict[str, str] = index_oids or {}
        self.audit_unavailable: str | None = audit_unavailable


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
    """判断路径是否位于代理运行时缓存目录下；命中时应从差异报告中忽略。"""
    # Git 内部路径始终使用 '/' 分隔，避免误拆 POSIX 文件名中的合法反斜杠
    return any(part in _IGNORED_RUNTIME_DIRS for part in path.split("/"))


def _run_git(
    cwd: str,
    args: list[str],
    timeout_sec: float = 10.0,
    *,
    input_data: str | None = None,
    strict_utf8: bool = False,
) -> subprocess.CompletedProcess[str] | None:
    """在指定目录执行 git 子命令，失败或超时时返回 `None`。"""
    git_exe = resolve_system_exe("git")
    if not git_exe:
        return None
    # Windows stdio MCP 服务主线程会持续阻塞读取父进程 stdin 管道；
    # 若不显式传入 stdin=DEVNULL，MSYS2 git.exe 会继承父进程 stdin 句柄并在内核态互锁挂起
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    # 对 -z 输出采用字节捕获再 UTF-8 解码，防止通用换行模式把文件名中的 CR 转换成 LF
    binary_mode = input_data is None and ("-z" in args or strict_utf8)
    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "timeout": timeout_sec,
        "check": False,
        "env": git_env,
        **popen_kwargs(),
    }
    if binary_mode:
        run_kwargs["text"] = False
    else:
        run_kwargs["text"] = True
        run_kwargs["encoding"] = "utf-8"
        run_kwargs["errors"] = "replace"
    if input_data is None:
        run_kwargs["stdin"] = subprocess.DEVNULL
    else:
        run_kwargs["input"] = input_data
    try:
        proc = subprocess.run([git_exe, "-C", cwd, *_SAFE_GIT_PREFIX, *args], **run_kwargs)
    except (OSError, subprocess.SubprocessError):
        return None
    if binary_mode:
        stdout_raw = proc.stdout if isinstance(proc.stdout, bytes) else b""
        stderr_raw = proc.stderr if isinstance(proc.stderr, bytes) else b""
        try:
            stdout_text = stdout_raw.decode("utf-8", errors="strict" if strict_utf8 else "replace")
        except UnicodeDecodeError:
            return None
        return subprocess.CompletedProcess(
            proc.args,
            proc.returncode,
            stdout=stdout_text,
            stderr=stderr_raw.decode("utf-8", errors="replace"),
        )
    return proc


def _disable_repo_filter_args(cwd: str) -> list[str] | None:
    """以严格 UTF-8 + NUL 分隔查询外部过滤器与 diff 驱动；探测、解码或解析异常时返回 `None` 失败关闭。"""
    probe = _run_git(
        cwd,
        [
            "config",
            "-z",
            "--name-only",
            "--get-regexp",
            r"^(filter\..+\.(clean|smudge|process)|diff\..+\.(command|textconv)|core\.sshCommand)$",
        ],
        strict_utf8=True,
    )
    if probe is None:
        return None
    # git config --get-regexp 返回 1 表示无匹配项，返回 0 表示存在匹配；其他非零码表示探测失败
    if probe.returncode == 1:
        return []
    if probe.returncode != 0:
        return None
    overrides: list[str] = []
    seen: set[str] = set()
    for raw_key in probe.stdout.split("\0"):
        if not raw_key:
            continue
        if "\ufffd" in raw_key or not _DANGEROUS_CONFIG_KEY_RE.fullmatch(raw_key):
            return None
        # Git 子节名区分大小写，必须按原始键去重
        if raw_key in seen:
            continue
        seen.add(raw_key)
        overrides.extend(["-c", f"{raw_key}="])
    return overrides


def _git_empty_tree_oid(cwd: str, *, after_head: str | None = None) -> str | None:
    """计算当前仓库对象格式（SHA-1/SHA-256）对应的空树哈希；SHA-256 探测失败时不回退 SHA-1。"""
    probe = _run_git(cwd, ["hash-object", "-t", "tree", "--stdin"], input_data="")
    if probe and probe.returncode == 0:
        oid = probe.stdout.strip()
        if _GIT_OID_RE.fullmatch(oid):
            return oid
    if after_head is not None and len(after_head) != len(_EMPTY_TREE_OID):
        return None
    return _EMPTY_TREE_OID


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


def _git_head(cwd: str) -> str | None:
    """读取当前仓库 HEAD 提交哈希；未产生首次提交或输出非哈希时返回 `None`。"""
    probe = _run_git(cwd, ["rev-parse", "--verify", "HEAD"])
    if not probe or probe.returncode != 0:
        return None
    oid = probe.stdout.strip()
    return oid if _GIT_OID_RE.fullmatch(oid) else None


def _parse_name_status_z(output: str) -> list[tuple[str, str]]:
    """解析 `git diff/diff-tree --name-status -z` 输出为 `(状态码, 路径)` 列表。"""
    tokens = output.split("\0")
    entries: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        status = tokens[idx]
        idx += 1
        if not status:
            continue
        if idx >= len(tokens):
            break
        if status[0] in {"R", "C"}:
            # 重命名/复制后紧跟旧路径与新路径，保留新路径
            idx += 1
            if idx >= len(tokens):
                break
        path = tokens[idx]
        idx += 1
        if path:
            entries.append((status, path))
    return entries


def _committed_changes(
    cwd: str,
    before_head: str | None,
    after_head: str | None,
    empty_tree_oid: str,
    filter_overrides: list[str],
) -> dict[str, str]:
    """当任务期间 HEAD 发生变化时，收集目标 `cwd` 内全部已提交文件（含空仓多提交）及其状态码。"""
    if before_head == after_head or after_head is None:
        return {}
    base_tree = before_head if before_head is not None else empty_tree_oid
    committed: dict[str, str] = {}
    proc = _run_git(
        cwd,
        [
            *filter_overrides,
            "diff",
            "--relative",
            "--name-status",
            "-z",
            "--no-ext-diff",
            "--no-textconv",
            base_tree,
            after_head,
            "--",
            ".",
        ],
    )
    if proc and proc.returncode == 0:
        for status, path in _parse_name_status_z(proc.stdout):
            if path and not _is_ignored_runtime_path(path):
                committed[path] = status[0]
    return committed


def _git_index_oids(cwd: str) -> dict[str, str]:
    """读取目标 `cwd` 下暂存区各文件的索引 blob OID，用于识别已暂存文件的二次暂存改动。"""
    proc = _run_git(cwd, ["ls-files", "--stage", "-z", "--", "."])
    if not proc or proc.returncode != 0 or not proc.stdout:
        return {}
    oids: dict[str, str] = {}
    for entry in proc.stdout.split("\0"):
        if not entry or "\t" not in entry:
            continue
        meta, path = entry.split("\t", 1)
        parts = meta.split()
        if len(parts) < 2 or not path or _is_ignored_runtime_path(path):
            continue
        oid = parts[1]
        if _GIT_OID_RE.fullmatch(oid):
            oids[path] = oid
    return oids


def _repo_rel_to_cwd_rel(raw_path: str, cwd_prefix: str) -> str | None:
    """将 Git 仓库根相对路径裁剪为目标 `cwd` 相对路径；越出 `cwd` 范围时返回 `None`。"""
    # Git -z 输出始终以 '/' 分隔目录，保留文件名中的反斜杠原样
    normalized = raw_path.lstrip("/")
    if not cwd_prefix:
        return normalized or None
    prefix_slash = f"{cwd_prefix}/"
    if not normalized.startswith(prefix_slash):
        return None
    rel = normalized[len(prefix_slash) :]
    return rel or None


def _is_within_cwd(cwd_path: Path, rel_path: str) -> Path | None:
    """校验目标相对路径（含中间目录解析）严格位于 `cwd_path` 内，防止符号链接越界读取。"""
    rel_parts = rel_path.split("/")
    if not rel_parts or any(part in {"", ".", ".."} for part in rel_parts):
        return None
    candidate = cwd_path.joinpath(*rel_parts)
    try:
        if not candidate.parent.resolve().is_relative_to(cwd_path):
            return None
    except OSError:
        return None
    return candidate


def get_git_status_map(cwd: str) -> _GitStatusMap | None:
    """抓取目标 `cwd` 范围内所有脏文件的相对路径、Git 状态码、索引 OID 与内容指纹快照。"""
    root = _git_root(cwd)
    if root is None:
        return None
    try:
        cwd_path = Path(cwd).expanduser().resolve()
        root_path = Path(root).expanduser().resolve()
    except OSError:
        return None
    try:
        rel_cwd = cwd_path.relative_to(root_path)
    except ValueError:
        return None
    cwd_prefix = "" if rel_cwd == Path(".") else rel_cwd.as_posix()

    filter_overrides = _disable_repo_filter_args(str(cwd_path))
    if filter_overrides is None:
        return _GitSnapshot(cwd_prefix=cwd_prefix, audit_unavailable="filter probe failed")
    # 使用 -z 与 -uall 确保中文/空格路径不被转义，并以 `-- .` 严格将范围限定在已验证的 cwd 内
    status_proc = _run_git(str(cwd_path), [*filter_overrides, "status", "--porcelain", "-uall", "-z", "--", "."])
    if status_proc is None or status_proc.returncode != 0:
        return None

    result = _GitSnapshot(
        head_oid=_git_head(str(cwd_path)),
        cwd_prefix=cwd_prefix,
        index_oids=_git_index_oids(str(cwd_path)),
    )
    entries = iter(status_proc.stdout.split("\0"))
    for line in entries:
        if len(line) < 4:
            continue
        code = line[:2]
        raw_path = line[3:]
        # 重命名（R）或复制（C）条目在 -z 输出中会紧跟一条旧路径，需要消费跳过
        if "R" in code or "C" in code:
            next(entries, None)
        rel_path = _repo_rel_to_cwd_rel(raw_path, cwd_prefix)
        if not rel_path or _is_ignored_runtime_path(rel_path):
            continue
        checked_path = _is_within_cwd(cwd_path, rel_path)
        fingerprint = _file_fingerprint(checked_path) if checked_path is not None else None
        result[rel_path] = (code, fingerprint)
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
    if isinstance(before_map, _GitSnapshot) and before_map.audit_unavailable:
        return {
            "is_git_repo": True,
            "changed_files": [],
            "diff_stat": f"[git audit unavailable: {before_map.audit_unavailable}]",
        }

    after_map = get_git_status_map(cwd)
    if after_map is None:
        return {"is_git_repo": False, "changed_files": [], "diff_stat": ""}
    if isinstance(after_map, _GitSnapshot) and after_map.audit_unavailable:
        return {
            "is_git_repo": True,
            "changed_files": [],
            "diff_stat": f"[git audit unavailable: {after_map.audit_unavailable}]",
        }

    before_head = before_map.head_oid if isinstance(before_map, _GitSnapshot) else None
    after_head = after_map.head_oid if isinstance(after_map, _GitSnapshot) else None
    before_index_oids = before_map.index_oids if isinstance(before_map, _GitSnapshot) else {}
    after_index_oids = after_map.index_oids if isinstance(after_map, _GitSnapshot) else {}
    filter_overrides = _disable_repo_filter_args(cwd)
    if filter_overrides is None:
        return {"is_git_repo": True, "changed_files": [], "diff_stat": "[git audit unavailable: filter probe failed]"}
    need_empty_tree = isinstance(before_map, _GitSnapshot) and before_head is None and after_head is not None
    empty_tree_oid = _git_empty_tree_oid(cwd, after_head=after_head) if need_empty_tree else _EMPTY_TREE_OID
    if empty_tree_oid is None:
        return {
            "is_git_repo": True,
            "changed_files": [],
            "diff_stat": "[git audit unavailable: empty tree probe failed]",
        }
    committed_map = (
        _committed_changes(cwd, before_head, after_head, empty_tree_oid, filter_overrides)
        if isinstance(before_map, _GitSnapshot)
        else {}
    )

    changed_by_path: dict[str, str] = {}
    # 检测新增、修改、暂存（含索引 OID 变化）、或内容指纹发生变化的脏文件
    for path, after_status in after_map.items():
        if _is_ignored_runtime_path(path):
            continue
        after_code, _ = after_status
        previous = before_map.get(path)
        index_changed = (
            isinstance(before_map, _GitSnapshot) and before_index_oids.get(path) != after_index_oids.get(path)
        )
        if index_changed or previous != (after_code if isinstance(previous, str) else after_status):
            changed_by_path[path] = after_code.strip() or after_code

    # 检测任务前为脏但任务后恢复干净（已提交或已还原）的文件
    for path in before_map:
        if _is_ignored_runtime_path(path):
            continue
        if path not in after_map:
            changed_by_path[path] = "committed" if path in committed_map else "reverted_or_committed"

    # 补充任务期间已提交且工作区恢复干净的文件，避免遗漏已提交修改
    for path, commit_status in committed_map.items():
        if path not in changed_by_path:
            changed_by_path[path] = f"committed({commit_status})"

    changed_files: list[ChangedFileEntry] = [
        {"path": path, "status": status} for path, status in sorted(changed_by_path.items())
    ]

    # 对受 Git 跟踪的文件运行 diff --stat（同时覆盖首次提交、空仓多提交、普通提交、已暂存与未暂存改动）
    changed_paths = [item["path"] for item in changed_files if item["status"] != "??"]
    diff_parts: list[str] = []
    if changed_paths:
        if before_head is not None:
            base_ref: str | None = before_head
        elif need_empty_tree:
            # 空仓库在任务期间产生了首次或多次提交时，以仓库对象格式对应的空树为基线计算真实增量
            base_ref = empty_tree_oid
        else:
            base_ref = after_head
        diff_args = [
            *filter_overrides,
            "--literal-pathspecs",
            "diff",
            "--relative",
            "--no-ext-diff",
            "--no-textconv",
        ]
        # 无基线提交（空仓库或测试桩）时分别统计已暂存与未暂存变更
        variants = (["--stat", base_ref],) if base_ref is not None else (["--cached", "--stat"], ["--stat"])
        for chunk in _chunk_paths(changed_paths):
            for variant in variants:
                diff_proc = _run_git(cwd, [*diff_args, *variant, "--", *chunk])
                if diff_proc and diff_proc.returncode == 0 and diff_proc.stdout.strip():
                    diff_parts.append(diff_proc.stdout.strip())

    # 若包含任务开始前已脏的跟踪文件，则显式标明统计口径（相对基线 HEAD，含先前未提交改动）
    if diff_parts and any(path in before_map for path in changed_paths):
        diff_parts.append("[note: diff_stat is relative to baseline HEAD and includes prior edits on pre-dirty files]")
    diff_stat = "\n".join(diff_parts)

    return {
        "is_git_repo": True,
        "changed_files": changed_files,
        "diff_stat": diff_stat,
    }
