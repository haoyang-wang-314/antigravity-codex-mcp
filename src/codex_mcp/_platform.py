"""跨平台进程管理、文件系统操作、文件锁与打包资源读取辅助模块。"""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, TypedDict


class UIBundleInfo(TypedDict):
    """单个打包 UI 资源文件的检查结果。"""

    path: str
    exists: bool
    size_bytes: int


class PopenPlatformKwargs(TypedDict, total=False):
    """跨平台 `subprocess.Popen` / `subprocess.run` 附加关键字参数。"""

    creationflags: int
    start_new_session: bool


def popen_kwargs() -> PopenPlatformKwargs:
    """返回适配当前操作系统的 `subprocess.Popen` 附加参数。

    - Windows 下使用 `CREATE_NO_WINDOW`，避免弹出多余的控制台窗口；
    - POSIX 平台下使用 `start_new_session=True`，让子进程独立成进程组，便于后续整组终止。
    """
    if sys.platform == "win32":
        creationflags: int = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return {"creationflags": creationflags}
    return {"start_new_session": True}


def safe_home() -> Path:
    """安全获取当前用户主目录；若环境异常无法解析，则回退到系统临时目录。"""
    try:
        return Path.home()
    except (RuntimeError, OSError):
        return Path(tempfile.gettempdir())


def safe_is_file(path: Path | str) -> bool:
    """判断路径是否为常规文件，屏蔽权限或坏路径导致的 `OSError`。"""
    try:
        return Path(path).is_file()
    except OSError:
        return False


def safe_is_dir(path: Path | str) -> bool:
    """判断路径是否为目录，屏蔽权限或坏路径导致的 `OSError`。"""
    try:
        return Path(path).is_dir()
    except OSError:
        return False


def resolve_default_data_dir(data_dir: str | Path | None = None) -> Path:
    """解析本地持久化数据目录，优先级：`--data-dir` > `CODEX_MCP_DATA_DIR` > `~/.gemini/config`。"""
    if data_dir is not None and str(data_dir).strip():
        return Path(data_dir).expanduser()
    env_dir = os.environ.get("CODEX_MCP_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return safe_home() / ".gemini" / "config"


def resolve_system_exe(name: str) -> str | None:
    """安全解析系统可执行文件（如 `git`、`powershell`），防止 Windows 下当前工作目录（CWD）劫持。"""
    cleaned = name.strip()
    if not cleaned:
        return None

    if sys.platform == "win32":
        lowered = cleaned.lower()
        system_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        # 对系统核心工具优先直接定位到 System32 固定路径
        if lowered in {"powershell", "powershell.exe"}:
            ps_exe = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            if safe_is_file(ps_exe):
                return os.path.normpath(str(ps_exe))
        elif lowered in {"taskkill", "taskkill.exe"}:
            tk_exe = system_root / "System32" / "taskkill.exe"
            if safe_is_file(tk_exe):
                return os.path.normpath(str(tk_exe))

        path_env = os.environ.get("PATH", "")
        pathext_raw = os.environ.get("PATHEXT") or ".EXE;.CMD;.BAT;.COM"
        pathext = [ext.lower() for ext in pathext_raw.split(";") if ext.strip()]
        # 检索 PATH 时优先选择原生可执行文件（.exe/.com），其次才是批处理包装脚本（.cmd/.bat）
        ordered_exts = sorted(
            pathext,
            key=lambda e: 0 if e in {".exe", ".com"} else (1 if e in {".cmd", ".bat"} else 2),
        )
        has_ext = bool(Path(cleaned).suffix)
        try:
            cwd_norm = os.path.normcase(os.path.abspath(os.getcwd()))
        except OSError:
            cwd_norm = ""

        for raw_dir in path_env.split(os.pathsep):
            entry = raw_dir.strip().strip('"')
            if not entry or entry == ".":
                continue
            try:
                # 跳过与当前工作目录相同的 PATH 条目，防止恶意工作区植入同名可执行文件
                if cwd_norm and os.path.normcase(os.path.abspath(entry)) == cwd_norm:
                    continue
            except OSError:
                continue
            base_dir = Path(entry)
            if not safe_is_dir(base_dir):
                continue
            candidates = [base_dir / cleaned] if has_ext else [base_dir / f"{cleaned}{ext}" for ext in ordered_exts]
            for cand in candidates:
                if safe_is_file(cand):
                    return os.path.normpath(str(cand))
        return None

    # POSIX 平台：仅检索非空且非 "." 的 PATH 目录，并检查可执行权限
    path_entries = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip() and p.strip() != "."]
    for entry in path_entries:
        cand = Path(entry) / cleaned
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return os.path.normpath(str(cand))
        except OSError:
            continue
    return None


def terminate_process_tree(proc: subprocess.Popen[Any], timeout: float = 5.0) -> None:
    """优雅关闭子进程标准输入并强制清理整个进程树，防止 Windows/POSIX 孙进程残留或阻塞管道。"""
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except OSError:
            pass

    if sys.platform == "win32":
        # Windows 下若父进程先退出，taskkill /T 将无法追踪已孤立的孙进程；
        # 因此在进程仍存活时优先执行进程树级强杀，一次性清理整棵子进程树
        if proc.poll() is None and proc.pid:
            taskkill = resolve_system_exe("taskkill")
            if taskkill:
                try:
                    subprocess.run(
                        [taskkill, "/PID", str(proc.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=5,
                        check=False,
                        **popen_kwargs(),
                    )
                except (OSError, subprocess.SubprocessError):
                    pass

        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=timeout)
            except (OSError, subprocess.SubprocessError):
                pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass
        return

    # POSIX 平台：先向主进程发送 SIGTERM 并等待退出，随后始终通过 killpg 清理同进程组内可能残留的子进程
    already_exited = proc.poll() is not None
    if not already_exited:
        try:
            proc.terminate()
            proc.wait(timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            pass

    killpg = getattr(os, "killpg", None)
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    if killpg is not None and proc.pid:
        try:
            killpg(proc.pid, sigkill)
        except OSError:
            pass

    if already_exited:
        return

    # 最终兜底：若进程组强杀后主进程仍未退出，则直接 kill 并回收句柄
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=2)
    except (OSError, subprocess.SubprocessError):
        pass


def atomic_write_text(
    path: Path,
    text: str,
    *,
    private: bool = True,
    encoding: str = "utf-8",
) -> None:
    """以原子方式将文本写入目标路径：先写入同目录临时文件并刷盘，再通过 `os.replace` 替换。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass

        # POSIX 平台下将敏感本地状态文件权限收敛为 0o600（仅属主可读写）
        if private and os.name == "posix":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass

        # Windows 上杀毒软件或并发读取可能短暂占用目标文件，这里做有限次指数退避重试
        attempts = 6 if sys.platform == "win32" else 2
        for attempt in range(attempts):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError:
                if attempt + 1 >= attempts:
                    raise
                time.sleep(0.02 * (attempt + 1))
    except Exception:
        # 写入或替换失败时清理残留临时文件
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@contextmanager
def file_lock(lock_path: Path, timeout: float = 5.0) -> Generator[None, None, None]:
    """跨平台建议性文件锁上下文管理器（Windows 使用 `msvcrt`，POSIX 使用 `fcntl`）。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if os.name == "posix":
            try:
                os.chmod(lock_path, 0o600)
            except OSError:
                pass

        if sys.platform == "win32":
            import msvcrt

            deadline = time.monotonic() + max(0.1, timeout)
            locked = False
            try:
                while True:
                    handle.seek(0)
                    try:
                        # 仅锁定第 1 字节作为互斥标记
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.02)
                yield
            finally:
                if locked:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass


def _ui_bundle_location(name: str) -> tuple[str, Path | Traversable]:
    """定位打包的 MCP App HTML 资源，优先采用 `CODEX_MCP_UI_DIR` 覆盖目录。"""
    filename = f"{name}.html"
    override = os.environ.get("CODEX_MCP_UI_DIR", "").strip()
    if override:
        target = Path(override).expanduser() / filename
        return str(target), target

    traversable = resources.files("codex_mcp").joinpath("ui_dist", filename)
    return f"package://codex_mcp/ui_dist/{filename}", traversable


def read_ui_bundle(name: str) -> str:
    """读取打包的 MCP App HTML 资源内容（支持通过 `CODEX_MCP_UI_DIR` 覆盖）。"""
    display_path, target = _ui_bundle_location(name)
    try:
        if not target.is_file():
            raise FileNotFoundError(
                f"UI bundle not found at {display_path}. Rebuild UI bundles with `npm run build` in `ui/`."
            )
        return target.read_text(encoding="utf-8")
    except OSError as exc:
        raise FileNotFoundError(f"UI bundle could not be read at {display_path}: {exc}") from exc


def inspect_ui_bundles() -> dict[str, UIBundleInfo]:
    """检查内置的 sidebar 与 dashboard UI 静态资源状态，供 `--doctor` 诊断使用。"""
    report: dict[str, UIBundleInfo] = {}
    for name in ("sidebar", "dashboard"):
        display_path, target = _ui_bundle_location(name)
        exists = False
        size = 0
        try:
            if isinstance(target, Path):
                info = target.stat()
                exists = stat.S_ISREG(info.st_mode)
                if exists:
                    size = info.st_size
            elif target.is_file():
                data = target.read_bytes()
                exists = True
                size = len(data)
        except OSError:
            pass
        report[name] = {"path": display_path, "exists": exists, "size_bytes": size}
    return report
