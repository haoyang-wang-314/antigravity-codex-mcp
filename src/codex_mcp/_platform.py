"""跨平台进程管理、文件系统操作、文件锁与打包资源读取辅助模块。"""

from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, NotRequired, TypedDict


class UIBundleInfo(TypedDict):
    """单个打包 UI 资源文件的检查结果。"""

    path: str
    exists: bool
    size_bytes: int
    valid: bool
    error: NotRequired[str]


def popen_kwargs() -> dict[str, Any]:
    """返回适配当前操作系统的 `subprocess.Popen` 附加参数。

    - Windows 下使用 `CREATE_NO_WINDOW`，避免弹出多余的控制台窗口；
    - POSIX 平台下使用 `start_new_session=True`，让子进程独立成进程组，便于后续整组终止。
    """
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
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


def assign_process_to_kill_job(proc: subprocess.Popen[Any]) -> int | None:
    """在 Windows 下将子进程绑定到 `KILL_ON_JOB_CLOSE` Job Object，确保整棵后代进程树可被可靠回收。"""
    if sys.platform != "win32" or not proc.pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _BasicLimitInfo(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _ExtendedLimitInfo(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimitInfo),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        info = _ExtendedLimitInfo()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000) | JOB_OBJECT_LIMIT_BREAKAWAY_OK (0x0800) 保留默认即可
        info.BasicLimitInformation.LimitFlags = 0x00002000
        # JobObjectExtendedLimitInformation = 9
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return None

        # PROCESS_SET_QUOTA (0x0100) | PROCESS_TERMINATE (0x0001)
        proc_handle = kernel32.OpenProcess(0x0101, False, proc.pid)
        if not proc_handle:
            kernel32.CloseHandle(job)
            return None
        try:
            if not kernel32.AssignProcessToJobObject(job, proc_handle):
                kernel32.CloseHandle(job)
                return None
        finally:
            kernel32.CloseHandle(proc_handle)

        return int(job)
    except Exception:
        return None


def _close_stdin_bounded(proc: subprocess.Popen[Any], timeout: float = 0.2) -> None:
    """始终以有界等待方式关闭子进程 stdin，避免未纳管后代持有管道读端时阻塞调用方生命周期锁。"""
    stdin = proc.stdin
    if stdin is None or getattr(stdin, "closed", False) is True:
        return

    import threading

    def _closer() -> None:
        try:
            stdin.close()
        except (OSError, ValueError):
            pass

    t = threading.Thread(target=_closer, daemon=True)
    t.start()
    t.join(timeout=timeout)


def close_process_job(job_handle: int | None) -> None:
    """终止并关闭 Windows Job Object 句柄，回收其中全部存活后代进程。"""
    if sys.platform != "win32" or not job_handle:
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = wintypes.HANDLE(job_handle)
        kernel32.TerminateJobObject(handle, 1)
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def terminate_process_tree(
    proc: subprocess.Popen[Any],
    timeout: float = 5.0,
    *,
    job_handle: int | None = None,
) -> None:
    """先终止整个子进程树再关闭标准输入管道，避免写线程持锁时关闭 stdin 导致死锁或 Windows 后代残留。"""
    try:
        if sys.platform == "win32":
            # 若已绑定 Windows Job Object，关闭句柄可立即清理整棵进程树（即使父进程已提前退出）
            if job_handle:
                close_process_job(job_handle)

            # 兜底或未绑定 Job 时，在进程仍存活期间通过 taskkill /T /F 强杀进程树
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
    finally:
        # 统一在进程树终止后以有界等待关闭 stdin，避免后代进程持有读端导致管道锁死锁
        _close_stdin_bounded(proc)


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

            deadline = time.monotonic() + max(0.0, float(timeout))
            locked = False
            try:
                while True:
                    handle.seek(0)
                    try:
                        # 仅锁定第 1 字节作为互斥标记
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError as exc:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(f"Timed out acquiring file lock: {lock_path}") from exc
                        time.sleep(min(0.02, remaining))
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

            deadline = time.monotonic() + max(0.0, float(timeout))
            locked = False
            try:
                while True:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except OSError as exc:
                        if exc.errno not in {errno.EACCES, errno.EAGAIN, getattr(errno, "EWOULDBLOCK", errno.EAGAIN)}:
                            raise
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(f"Timed out acquiring file lock: {lock_path}") from exc
                        time.sleep(min(0.02, remaining))
                yield
            finally:
                if locked:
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


def _inspect_single_ui_bundle(name: str) -> tuple[UIBundleInfo, str | None]:
    """统一读取并校验单个 UI 资源包为非空且有效 UTF-8 文本，供读取与自检共用。"""
    display_path, target = _ui_bundle_location(name)
    exists = False
    size = 0
    valid = False
    text: str | None = None
    error: str | None = None
    try:
        if target.is_file():
            exists = True
            raw = target.read_bytes()
            size = len(raw)
            if not raw:
                error = f"UI bundle '{name}' is empty at {display_path}."
            else:
                decoded = raw.decode("utf-8")
                if not decoded.strip():
                    error = f"UI bundle '{name}' contains only whitespace at {display_path}."
                else:
                    text = decoded
                    valid = True
        else:
            error = (
                f"UI bundle '{name}' not found at {display_path}. Rebuild UI bundles with `npm run build` in `ui/`."
            )
    except UnicodeDecodeError as exc:
        error = f"UI bundle '{name}' contains invalid UTF-8 at {display_path}: {exc}"
    except OSError as exc:
        error = f"UI bundle '{name}' could not be read at {display_path}: {exc}"

    info: UIBundleInfo = {
        "path": display_path,
        "exists": exists,
        "size_bytes": size,
        "valid": valid,
    }
    if error is not None:
        info["error"] = error
    return info, text


def read_ui_bundle(name: str) -> str:
    """读取并校验打包的 MCP App HTML 资源内容（支持通过 `CODEX_MCP_UI_DIR` 覆盖）。"""
    info, text = _inspect_single_ui_bundle(name)
    if text is not None:
        return text
    message = info.get("error") or f"UI bundle '{name}' is invalid at {info['path']}."
    if not info["exists"]:
        raise FileNotFoundError(message)
    raise ValueError(message)


def inspect_ui_bundles() -> dict[str, UIBundleInfo]:
    """检查内置的 sidebar 与 dashboard UI 静态资源状态（非空且 UTF-8 可解码），供 `--doctor` 使用。"""
    return {name: _inspect_single_ui_bundle(name)[0] for name in ("sidebar", "dashboard")}
