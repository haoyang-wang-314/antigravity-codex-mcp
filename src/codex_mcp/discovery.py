"""Cross-platform OpenAI Codex binary discovery and local defaults reader."""

from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
from typing import Any

from codex_mcp._platform import popen_kwargs, resolve_system_exe, safe_home, safe_is_file


_VERSION_RE = re.compile(r"(\d+(?:\.\d+)+)")
_WINDOWS_VALID_EXTS = frozenset({".exe", ".cmd", ".bat", ".com"})
_CMD_JS_TARGET_RE = re.compile(
    r"""(?:%~?dp0%?|%dp0%)[\\/]+([^\r\n"']+\.(?:m?js|cjs))""",
    re.IGNORECASE,
)
_CMD_EXE_TARGET_RE = re.compile(
    r"""(?:%~?dp0%?|%dp0%)[\\/]+([^\r\n"']+\.exe)""",
    re.IGNORECASE,
)


def _build_windows_appx_re() -> re.Pattern[str]:
    drive = os.environ.get("SystemDrive", "C:").strip().rstrip("\\/")
    if len(drive) == 1 and drive.isalpha():
        drive = f"{drive}:"
    elif not re.fullmatch(r"[A-Za-z]:", drive):
        drive = "C:"
    return re.compile(
        rf"({re.escape(drive)}[\\/]+Program Files[\\/]+WindowsApps[\\/]+OpenAI\.Codex_[^\\/\"']+)",
        re.IGNORECASE,
    )


def _parse_version_tuple(text: str) -> tuple[int, ...]:
    match = _VERSION_RE.search(text)
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(1).split("."))


def _safe_glob(pattern: str) -> list[str]:
    try:
        return sorted(glob.glob(pattern), key=_parse_version_tuple, reverse=True)
    except OSError:
        return []


def _is_usable_executable(path_str: str) -> bool:
    if not path_str:
        return False
    try:
        if not os.path.isfile(path_str):
            return False
        if sys.platform == "win32":
            return Path(path_str).suffix.lower() in _WINDOWS_VALID_EXTS
        return os.access(path_str, os.X_OK)
    except OSError:
        return False


def _query_appx_install_location() -> str | None:
    ps_exe = resolve_system_exe("powershell")
    if not ps_exe:
        return None
    try:
        proc = subprocess.run(
            [
                ps_exe,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-AppxPackage OpenAI.Codex).InstallLocation",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            **popen_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    location = proc.stdout.strip()
    return location or None


def _extract_windowsapps_root_from_config(config_path: Path) -> str | None:
    try:
        raw = config_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    match = _build_windows_appx_re().search(raw)
    if not match:
        return None
    return os.path.normpath(match.group(1))


def _find_npm_vendor_codex_exe(npm_root_or_bin: Path) -> str | None:
    """Locate a native @openai/codex vendor codex.exe inside an npm/pnpm prefix."""
    pkg_dir = (
        npm_root_or_bin / "node_modules" / "@openai" / "codex"
        if npm_root_or_bin.name != "codex"
        else npm_root_or_bin
    )
    direct = pkg_dir / "bin" / "codex.exe"
    if _is_usable_executable(str(direct)):
        return os.path.normpath(str(direct))
    for pattern in (
        str(pkg_dir / "vendor" / "*" / "codex" / "codex.exe"),
        str(pkg_dir / "vendor" / "*" / "codex*.exe"),
    ):
        for hit in _safe_glob(pattern):
            if _is_usable_executable(hit):
                return os.path.normpath(hit)
    return None


def _ide_extension_candidates(home: Path, *, windows: bool) -> list[str]:
    candidates: list[str] = []
    binary = "codex.exe" if windows else "codex"
    for dotdir in (".vscode", ".cursor", ".antigravity"):
        ext_glob = str(home / dotdir / "extensions" / "openai.chatgpt-*" / "bin" / "*" / binary)
        candidates.extend(_safe_glob(ext_glob))
    return candidates


def _resolve_which_windows() -> str | None:
    exe_hit = shutil.which("codex.exe")
    if exe_hit and _is_usable_executable(exe_hit):
        return os.path.normpath(exe_hit)

    hit = shutil.which("codex")
    if not hit:
        return None

    hit_path = Path(hit)
    ext = hit_path.suffix.lower()
    if ext not in _WINDOWS_VALID_EXTS:
        # Reject .ps1 or extensionless shell shims; check sibling .exe/.cmd/.bat in same dir
        for alt_ext in (".exe", ".cmd", ".bat"):
            alt = hit_path.with_suffix(alt_ext)
            if _is_usable_executable(str(alt)):
                if alt_ext in {".cmd", ".bat"}:
                    vendor = _find_npm_vendor_codex_exe(alt.parent)
                    if vendor:
                        return vendor
                return os.path.normpath(str(alt))
        return None

    if ext in {".cmd", ".bat"}:
        vendor = _find_npm_vendor_codex_exe(hit_path.parent)
        if vendor:
            return vendor

    if _is_usable_executable(hit):
        return os.path.normpath(hit)
    return None


def _windows_probe_candidates(
    *,
    config_path: Path | None,
    appx_location_fn: Any,
) -> list[str]:
    home = safe_home()
    candidates: list[str] = []

    cfg_file = config_path or (home / ".codex" / "config.toml")
    cfg_root = _extract_windowsapps_root_from_config(cfg_file)
    if cfg_root:
        cand = str(Path(cfg_root) / "app" / "resources" / "codex.exe")
        if _is_usable_executable(cand):
            return [cand]

    appx_root = appx_location_fn()
    if appx_root:
        cand = str(Path(appx_root) / "app" / "resources" / "codex.exe")
        if _is_usable_executable(cand):
            return [cand]

    program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
    glob_hits = _safe_glob(str(Path(program_files) / "WindowsApps" / "OpenAI.Codex_*" / "app" / "resources" / "codex.exe"))
    candidates.extend(glob_hits)
    candidates.append(str(home / ".codex" / ".sandbox-bin" / "codex.exe"))

    appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    localappdata = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))

    npm_dir = appdata / "npm"
    vendor_exe = _find_npm_vendor_codex_exe(npm_dir)
    if vendor_exe:
        candidates.append(vendor_exe)

    pnpm_dir = localappdata / "pnpm"
    pnpm_vendor = _find_npm_vendor_codex_exe(pnpm_dir)
    if pnpm_vendor:
        candidates.append(pnpm_vendor)

    candidates.extend(
        [
            str(npm_dir / "codex.exe"),
            str(pnpm_dir / "codex.exe"),
            str(home / ".bun" / "bin" / "codex.exe"),
            str(home / "scoop" / "shims" / "codex.exe"),
            str(localappdata / "Microsoft" / "WinGet" / "Links" / "codex.exe"),
        ]
    )
    candidates.extend(_ide_extension_candidates(home, windows=True))

    # .cmd/.bat shims only after all native .exe candidates
    candidates.extend(
        [
            str(npm_dir / "codex.cmd"),
            str(pnpm_dir / "codex.cmd"),
            str(home / "scoop" / "shims" / "codex.cmd"),
        ]
    )
    return candidates


def _macos_probe_candidates() -> list[str]:
    home = safe_home()
    candidates = [
        "/Applications/Codex.app/Contents/Resources/codex",
        str(home / "Applications" / "Codex.app" / "Contents" / "Resources" / "codex"),
        "/opt/homebrew/bin/codex",
        "/usr/local/bin/codex",
        str(home / ".local" / "bin" / "codex"),
        str(home / "Library" / "pnpm" / "codex"),
        str(home / ".npm-global" / "bin" / "codex"),
        str(home / ".volta" / "bin" / "codex"),
        str(home / ".local" / "share" / "mise" / "shims" / "codex"),
        str(home / ".asdf" / "shims" / "codex"),
        str(home / ".cargo" / "bin" / "codex"),
        str(home / ".bun" / "bin" / "codex"),
    ]
    candidates.extend(_safe_glob(str(home / ".nvm" / "versions" / "node" / "*" / "bin" / "codex")))
    candidates.extend(_safe_glob(str(home / ".fnm" / "node-versions" / "*" / "installation" / "bin" / "codex")))
    candidates.extend(
        _safe_glob(
            str(home / "Library" / "Application Support" / "fnm" / "node-versions" / "*" / "installation" / "bin" / "codex")
        )
    )
    candidates.extend(_ide_extension_candidates(home, windows=False))
    return candidates


def _linux_probe_candidates() -> list[str]:
    home = safe_home()
    candidates = [
        str(home / ".local" / "bin" / "codex"),
        "/usr/local/bin/codex",
        "/home/linuxbrew/.linuxbrew/bin/codex",
        "/snap/bin/codex",
        str(home / ".local" / "share" / "pnpm" / "codex"),
        str(home / ".npm-global" / "bin" / "codex"),
        str(home / ".volta" / "bin" / "codex"),
        str(home / ".local" / "share" / "mise" / "shims" / "codex"),
        str(home / ".asdf" / "shims" / "codex"),
        str(home / ".cargo" / "bin" / "codex"),
        str(home / ".bun" / "bin" / "codex"),
    ]
    candidates.extend(_safe_glob(str(home / ".nvm" / "versions" / "node" / "*" / "bin" / "codex")))
    candidates.extend(_safe_glob(str(home / ".fnm" / "node-versions" / "*" / "installation" / "bin" / "codex")))
    candidates.extend(
        _safe_glob(str(home / ".local" / "share" / "fnm" / "node-versions" / "*" / "installation" / "bin" / "codex"))
    )
    candidates.extend(_ide_extension_candidates(home, windows=False))
    return candidates


def find_codex_exe(
    explicit_path: str | None = None,
    *,
    config_path: Path | None = None,
    appx_location_fn: Any = _query_appx_install_location,
) -> str:
    """Resolve the best available local official OpenAI Codex binary lazily."""
    if explicit_path and _is_usable_executable(explicit_path):
        return os.path.normpath(explicit_path)

    env_bin = os.environ.get("CODEX_BIN", "").strip()
    if env_bin and _is_usable_executable(env_bin):
        return os.path.normpath(env_bin)

    if sys.platform == "win32":
        which_win = _resolve_which_windows()
        if which_win:
            return which_win
        candidates = _windows_probe_candidates(
            config_path=config_path,
            appx_location_fn=appx_location_fn,
        )
    else:
        which_bin = shutil.which("codex")
        if which_bin and _is_usable_executable(which_bin):
            return os.path.normpath(which_bin)
        if sys.platform == "darwin":
            candidates = _macos_probe_candidates()
        elif sys.platform.startswith("linux"):
            candidates = _linux_probe_candidates()
        else:
            candidates = []

    for candidate in candidates:
        if _is_usable_executable(candidate):
            return os.path.normpath(candidate)

    raise FileNotFoundError(
        "Unable to locate Codex. Set CODEX_BIN or install OpenAI Codex."
    )


def resolve_launch_command(exe: str) -> list[str]:
    """Resolve Windows .cmd/.bat shims to native codex.exe or [node.exe, entry.js] when possible."""
    if sys.platform != "win32":
        return [exe]

    exe_path = Path(exe)
    if exe_path.suffix.lower() not in {".cmd", ".bat"}:
        return [exe]

    shim_dir = exe_path.parent
    vendor_exe = _find_npm_vendor_codex_exe(shim_dir)
    if vendor_exe:
        return [vendor_exe]

    js_target: Path | None = None
    try:
        shim_text = exe_path.read_text(encoding="utf-8", errors="ignore")[:8192]
    except OSError:
        shim_text = ""

    if shim_text:
        js_match = _CMD_JS_TARGET_RE.search(shim_text)
        if js_match:
            candidate_js = shim_dir / js_match.group(1)
            if safe_is_file(candidate_js):
                js_target = candidate_js

        if js_target is None:
            exe_match = _CMD_EXE_TARGET_RE.search(shim_text)
            if exe_match and Path(exe_match.group(1)).name.lower() != "node.exe":
                candidate_exe = (shim_dir / exe_match.group(1)).resolve()
                if _is_usable_executable(str(candidate_exe)):
                    return [os.path.normpath(str(candidate_exe))]

    if js_target is None:
        fallback_js = shim_dir / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        if safe_is_file(fallback_js):
            js_target = fallback_js

    if js_target is not None:
        local_node = shim_dir / "node.exe"
        node_exe = os.path.normpath(str(local_node)) if safe_is_file(local_node) else resolve_system_exe("node")
        if node_exe:
            return [node_exe, os.path.normpath(str(js_target))]

    return [exe]


def read_codex_defaults(codex_home: Path | None = None) -> dict[str, Any]:
    """Read default model, reasoning effort, and cached model metadata from ~/.codex."""
    base = codex_home or (safe_home() / ".codex")
    config_path = base / "config.toml"
    cache_path = base / "models_cache.json"

    defaults: dict[str, Any] = {
        "default_model": None,
        "default_reasoning_effort": None,
        "service_tier": None,
        "cached_models": {},
    }

    try:
        parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
        defaults["default_model"] = parsed.get("model")
        defaults["default_reasoning_effort"] = parsed.get("model_reasoning_effort")
        defaults["service_tier"] = parsed.get("service_tier")
    except (OSError, tomllib.TOMLDecodeError):
        pass

    try:
        cache_data = json.loads(cache_path.read_text(encoding="utf-8"))
        for item in cache_data.get("models", []):
            slug = item.get("slug")
            if not slug:
                continue
            defaults["cached_models"][slug] = {
                "slug": slug,
                "display_name": item.get("display_name") or slug,
                "description": item.get("description") or "",
                "default_reasoning_level": item.get("default_reasoning_level"),
                "supported_reasoning_levels": [
                    lvl.get("effort")
                    for lvl in (item.get("supported_reasoning_levels") or [])
                    if lvl.get("effort")
                ],
                "visibility": item.get("visibility", "list"),
                "priority": item.get("priority", 999),
            }
    except (OSError, ValueError):
        pass

    return defaults
