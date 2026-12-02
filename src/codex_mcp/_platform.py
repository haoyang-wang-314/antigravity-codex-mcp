"""Cross-platform process, filesystem, locking, and resource helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any


def popen_kwargs() -> dict[str, Any]:
    """Return platform-specific subprocess.Popen keyword arguments."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {"start_new_session": True}


def safe_home() -> Path:
    """Return the user's home directory, falling back to temp if unavailable."""
    try:
        return Path.home()
    except (RuntimeError, OSError):
        return Path(tempfile.gettempdir())


def safe_is_file(path: Path | str) -> bool:
    """Check whether *path* is a regular file without raising OSError."""
    try:
        return Path(path).is_file()
    except OSError:
        return False


def safe_is_dir(path: Path | str) -> bool:
    """Check whether *path* is a directory without raising OSError."""
    try:
        return Path(path).is_dir()
    except OSError:
        return False


def resolve_default_data_dir(data_dir: str | Path | None = None) -> Path:
    """Resolve persistent local storage directory (--data-dir > CODEX_MCP_DATA_DIR > ~/.gemini/config)."""
    if data_dir is not None and str(data_dir).strip():
        return Path(data_dir).expanduser()
    env_dir = os.environ.get("CODEX_MCP_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return safe_home() / ".gemini" / "config"


def resolve_system_exe(name: str) -> str | None:
    """Resolve a system executable (e.g. git, powershell) without Windows CWD hijacking."""
    cleaned = name.strip()
    if not cleaned:
        return None

    if sys.platform == "win32":
        lowered = cleaned.lower()
        system_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        if lowered in {"powershell", "powershell.exe"}:
            ps_exe = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            if safe_is_file(ps_exe):
                return os.path.normpath(str(ps_exe))
        elif lowered in {"taskkill", "taskkill.exe"}:
            tk_exe = system_root / "System32" / "taskkill.exe"
            if safe_is_file(tk_exe):
                return os.path.normpath(str(tk_exe))

        path_env = os.environ.get("PATH", "")
        pathext_raw = os.environ.get("PATHEXT", ".EXE;.CMD;.BAT;.COM")
        pathext = [ext.lower() for ext in pathext_raw.split(";") if ext.strip()]
        # Prefer native executables over batch shims when searching PATH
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

    # POSIX: search PATH entries only, skipping empty / "." entries
    path_entries = [
        p for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip() and p.strip() != "."
    ]
    for entry in path_entries:
        cand = Path(entry) / cleaned
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return os.path.normpath(str(cand))
        except OSError:
            continue
    return None


def terminate_process_tree(proc: subprocess.Popen[Any], timeout: float = 5.0) -> None:
    """Gracefully close stdin, terminate a subprocess, and escalate to process-tree kill if needed."""
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except OSError:
            pass

    if proc.poll() is not None:
        return

    try:
        proc.terminate()
        proc.wait(timeout=timeout)
        return
    except (OSError, subprocess.SubprocessError):
        pass

    if sys.platform == "win32":
        taskkill = resolve_system_exe("taskkill")
        if taskkill and proc.pid:
            try:
                subprocess.run(
                    [taskkill, "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                    **popen_kwargs(),
                )
            except (OSError, subprocess.SubprocessError):
                pass
    else:
        killpg = getattr(os, "killpg", None)
        sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
        if killpg is not None and proc.pid:
            try:
                killpg(proc.pid, sigkill)
            except OSError:
                pass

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
    """Atomically write *text* to *path* using a same-directory temp file and os.replace."""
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

        if private and os.name == "posix":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass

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
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@contextmanager
def file_lock(lock_path: Path, timeout: float = 5.0) -> Iterator[None]:
    """Cross-platform advisory file lock context manager."""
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


def _ui_bundle_location(name: str) -> tuple[str, Any]:
    filename = f"{name}.html"
    override = os.environ.get("CODEX_MCP_UI_DIR", "").strip()
    if override:
        target = Path(override).expanduser() / filename
        return str(target), target

    traversable = resources.files("codex_mcp").joinpath("ui_dist", filename)
    return f"package://codex_mcp/ui_dist/{filename}", traversable


def read_ui_bundle(name: str) -> str:
    """Read a packaged MCP App HTML bundle (honoring CODEX_MCP_UI_DIR override)."""
    display_path, target = _ui_bundle_location(name)
    try:
        if not target.is_file():
            raise FileNotFoundError(
                f"UI bundle not found at {display_path}. Rebuild UI bundles with `npm run build` in `ui/`."
            )
        return target.read_text(encoding="utf-8")
    except OSError as exc:
        raise FileNotFoundError(
            f"UI bundle could not be read at {display_path}: {exc}"
        ) from exc


def inspect_ui_bundles() -> dict[str, dict[str, Any]]:
    """Inspect bundled sidebar/dashboard UI HTML assets for --doctor."""
    report: dict[str, dict[str, Any]] = {}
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
            else:
                if target.is_file():
                    data = target.read_bytes()
                    exists = True
                    size = len(data)
        except OSError:
            pass
        report[name] = {"path": display_path, "exists": exists, "size_bytes": size}
    return report
