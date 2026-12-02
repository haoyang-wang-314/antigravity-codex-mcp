"""跨平台 OpenAI Codex 可执行文件自动发现与本地默认配置读取模块。"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict, cast

from codex_mcp._platform import popen_kwargs, resolve_system_exe, safe_home, safe_is_dir, safe_is_file

# 用于从安装路径中提取版本号，按最新版本优先排序
_VERSION_RE: re.Pattern[str] = re.compile(r"(\d+(?:\.\d+)+)")
# Windows 下允许直接作为 Codex 入口执行的合法扩展名（刻意排除 .ps1 等脚本）
_WINDOWS_VALID_EXTS: frozenset[str] = frozenset({".exe", ".cmd", ".bat", ".com"})
# 从 npm/pnpm 生成的 .cmd 包装脚本中解析目标 JS 入口路径
_CMD_JS_TARGET_RE: re.Pattern[str] = re.compile(
    r"""(?:%~?dp0%?|%dp0%)[\\/]+([^\r\n"']+\.(?:m?js|cjs))""",
    re.IGNORECASE,
)
# 从 .cmd 包装脚本中解析目标原生 .exe 路径
_CMD_EXE_TARGET_RE: re.Pattern[str] = re.compile(
    r"""(?:%~?dp0%?|%dp0%)[\\/]+([^\r\n"']+\.exe)""",
    re.IGNORECASE,
)


class CachedModelMetadata(TypedDict):
    """本地 `~/.codex/models_cache.json` 中缓存的模型元数据。"""

    slug: str
    display_name: str
    description: str
    default_reasoning_level: str | None
    supported_reasoning_levels: list[str]
    visibility: str
    priority: int


class CodexDefaults(TypedDict):
    """从 `~/.codex` 读取的默认模型、推理强度与缓存模型字典。"""

    default_model: str | None
    default_reasoning_effort: str | None
    service_tier: str | None
    cached_models: dict[str, CachedModelMetadata]


def _build_windows_appx_re() -> re.Pattern[str]:
    """构造用于匹配 WindowsApps 中 OpenAI.Codex 安装目录的正则表达式。"""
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
    """从路径字符串中提取语义化版本元组，用于降序挑选最新版本。"""
    match = _VERSION_RE.search(text)
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(1).split("."))


def _safe_glob(pattern: str) -> list[str]:
    """安全执行路径通配匹配并按版本号降序排列，屏蔽底层 `OSError`。"""
    try:
        return sorted(glob.glob(pattern), key=_parse_version_tuple, reverse=True)
    except OSError:
        return []


def _is_usable_executable(path_str: str) -> bool:
    """检查候选路径是否为当前平台可直接运行的可执行文件。"""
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
    """在 Windows 下通过 PowerShell 查询 Microsoft Store 版 OpenAI.Codex 的安装根目录。"""
    ps_exe = resolve_system_exe("powershell")
    if not ps_exe:
        return None
    try:
        # 显式隔离 stdin=DEVNULL，避免在 stdio MCP 服务下继承父进程输入管道
        proc = subprocess.run(
            [
                ps_exe,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-AppxPackage OpenAI.Codex).InstallLocation",
            ],
            stdin=subprocess.DEVNULL,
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
    """从 `~/.codex/config.toml` 文本中尝试提取 WindowsApps 安装路径，避免启动 PowerShell 查询。"""
    try:
        raw = config_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    match = _build_windows_appx_re().search(raw)
    if not match:
        return None
    return os.path.normpath(match.group(1))


def _find_npm_vendor_codex_exe(npm_root_or_bin: Path) -> str | None:
    """在 npm/pnpm 全局目录中定位 `@openai/codex` 内置的原生 `codex.exe` 二进制文件。"""
    pkg_dir = (
        npm_root_or_bin / "node_modules" / "@openai" / "codex" if npm_root_or_bin.name != "codex" else npm_root_or_bin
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
    """收集 VS Code / Cursor / Antigravity 扩展目录中附带的 Codex 二进制候选路径。"""
    candidates: list[str] = []
    binary = "codex.exe" if windows else "codex"
    for dotdir in (".vscode", ".cursor", ".antigravity"):
        ext_glob = str(home / dotdir / "extensions" / "openai.chatgpt-*" / "bin" / "*" / binary)
        candidates.extend(_safe_glob(ext_glob))
    return candidates


def _resolve_which_windows() -> str | None:
    """在跳过当前工作目录（防止 CWD 劫持）的前提下扫描 Windows PATH 解析 Codex，优先原生 `.exe` 并穿透 npm `.cmd`。"""
    path_env = os.environ.get("PATH", "")
    pathext_raw = os.environ.get("PATHEXT") or ".EXE;.CMD;.BAT;.COM"
    pathext = [
        ext.lower() for ext in pathext_raw.split(";") if ext.strip() and ext.strip().lower() in _WINDOWS_VALID_EXTS
    ]
    if not pathext:
        pathext = [".exe", ".cmd", ".bat", ".com"]
    # 检索 PATH 时优先原生可执行文件（.exe/.com），其次批处理包装脚本（.cmd/.bat）
    ordered_exts = sorted(
        pathext,
        key=lambda e: 0 if e in {".exe", ".com"} else 1,
    )
    try:
        cwd_norm = os.path.normcase(os.path.abspath(os.getcwd()))
    except OSError:
        cwd_norm = ""

    for raw_dir in path_env.split(os.pathsep):
        entry = raw_dir.strip().strip('"')
        if not entry or entry == ".":
            continue
        try:
            # 跳过与当前工作目录相同的 PATH 条目，防止恶意工作区植入同名 codex.exe / codex.cmd
            if cwd_norm and os.path.normcase(os.path.abspath(entry)) == cwd_norm:
                continue
        except OSError:
            continue
        base_dir = Path(entry)
        if not safe_is_dir(base_dir):
            continue
        for ext in ordered_exts:
            cand = base_dir / f"codex{ext}"
            if not _is_usable_executable(str(cand)):
                continue
            if ext in {".cmd", ".bat"}:
                vendor = _find_npm_vendor_codex_exe(cand.parent)
                if vendor:
                    return vendor
            return os.path.normpath(str(cand))
    return None


def resolve_codex_home(codex_home: Path | None = None) -> Path:
    """解析 Codex 配置根目录，优先级：显式参数 > 环境变量 `CODEX_HOME` > `~/.codex`。"""
    if codex_home is not None:
        return codex_home
    env_home = os.environ.get("CODEX_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser()
    return safe_home() / ".codex"


def _windows_probe_candidates(
    *,
    config_path: Path | None,
    appx_location_fn: Callable[[], str | None],
) -> list[str]:
    """按优先级生成 Windows 平台的 Codex 候选安装路径列表。"""
    home = safe_home()
    codex_home = resolve_codex_home()
    candidates: list[str] = []

    # 1. 优先从 config.toml 缓存的 WindowsApps 路径直接命中
    cfg_file = config_path or (codex_home / "config.toml")
    cfg_root = _extract_windowsapps_root_from_config(cfg_file)
    if cfg_root:
        cand = str(Path(cfg_root) / "app" / "resources" / "codex.exe")
        if _is_usable_executable(cand):
            return [cand]

    # 2. 通过 Appx 查询桌面版安装路径
    appx_root = appx_location_fn()
    if appx_root:
        cand = str(Path(appx_root) / "app" / "resources" / "codex.exe")
        if _is_usable_executable(cand):
            return [cand]

    # 3. 扫描 WindowsApps、sandbox-bin 与常见包管理器（npm/pnpm/bun/scoop/winget）
    program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
    appx_glob = str(Path(program_files) / "WindowsApps" / "OpenAI.Codex_*" / "app" / "resources" / "codex.exe")
    candidates.extend(_safe_glob(appx_glob))
    candidates.append(str(codex_home / ".sandbox-bin" / "codex.exe"))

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

    # 4. 仅在所有原生 .exe 候选均未命中时，回退到 .cmd 批处理包装脚本
    candidates.extend(
        [
            str(npm_dir / "codex.cmd"),
            str(pnpm_dir / "codex.cmd"),
            str(home / "scoop" / "shims" / "codex.cmd"),
        ]
    )
    return candidates


def _macos_probe_candidates() -> list[str]:
    """按优先级生成 macOS 平台的 Codex 候选安装路径列表。"""
    home = safe_home()
    candidates: list[str] = [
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
    fnm_app_support = str(
        home / "Library" / "Application Support" / "fnm" / "node-versions" / "*" / "installation" / "bin" / "codex"
    )
    candidates.extend(_safe_glob(fnm_app_support))
    candidates.extend(_ide_extension_candidates(home, windows=False))
    return candidates


def _linux_probe_candidates() -> list[str]:
    """按优先级生成 Linux 平台的 Codex 候选安装路径列表。"""
    home = safe_home()
    candidates: list[str] = [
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
    fnm_local_share = str(home / ".local" / "share" / "fnm" / "node-versions" / "*" / "installation" / "bin" / "codex")
    candidates.extend(_safe_glob(fnm_local_share))
    candidates.extend(_ide_extension_candidates(home, windows=False))
    return candidates


def find_codex_exe(
    explicit_path: str | None = None,
    *,
    config_path: Path | None = None,
    appx_location_fn: Callable[[], str | None] = _query_appx_install_location,
) -> str:
    """按优先级惰性解析本机可用的官方 OpenAI Codex 可执行文件路径。

    解析顺序：显式参数 `explicit_path` > 环境变量 `CODEX_BIN` > PATH 查找 > 平台常见安装目录探测。
    """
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

    raise FileNotFoundError("Unable to locate Codex. Set CODEX_BIN or install OpenAI Codex.")


def resolve_launch_command(exe: str) -> list[str]:
    """将 Windows `.cmd`/`.bat` 包装脚本尽可能解包为原生 `codex.exe` 或 `[node.exe, entry.js]`。

    这样可以避免经由 `cmd.exe` 中转带来的信号传递异常、参数转义风险与残留子进程问题。
    """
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


def read_codex_defaults(codex_home: Path | None = None) -> CodexDefaults:
    """从 `CODEX_HOME`（默认 `~/.codex`）下的 `config.toml` 与 `models_cache.json` 读取默认配置与模型缓存。"""
    base = resolve_codex_home(codex_home)
    config_path = base / "config.toml"
    cache_path = base / "models_cache.json"

    cached_models: dict[str, CachedModelMetadata] = {}
    defaults: CodexDefaults = {
        "default_model": None,
        "default_reasoning_effort": None,
        "service_tier": None,
        "cached_models": cached_models,
    }

    # 读取用户默认配置（模型、推理强度、服务档位）
    try:
        parsed: dict[str, Any] = tomllib.loads(config_path.read_text(encoding="utf-8"))
        raw_model = parsed.get("model")
        raw_effort = parsed.get("model_reasoning_effort")
        raw_tier = parsed.get("service_tier")
        defaults["default_model"] = raw_model if isinstance(raw_model, str) else None
        defaults["default_reasoning_effort"] = raw_effort if isinstance(raw_effort, str) else None
        defaults["service_tier"] = raw_tier if isinstance(raw_tier, str) else None
    except (OSError, tomllib.TOMLDecodeError):
        pass

    # 读取 Codex CLI 缓存的模型列表与各自支持的推理强度等级
    try:
        raw_cache: Any = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(raw_cache, dict):
            cache_dict = cast(dict[str, Any], raw_cache)
            raw_models = cache_dict.get("models")
            if isinstance(raw_models, list):
                for raw_item in cast(list[Any], raw_models):
                    if not isinstance(raw_item, dict):
                        continue
                    item = cast(dict[str, Any], raw_item)
                    slug = item.get("slug")
                    if not isinstance(slug, str) or not slug:
                        continue
                    display_name_raw = item.get("display_name")
                    description_raw = item.get("description")
                    default_level_raw = item.get("default_reasoning_level")
                    visibility_raw = item.get("visibility")
                    priority_raw = item.get("priority")

                    supported_levels: list[str] = []
                    raw_levels = item.get("supported_reasoning_levels")
                    if isinstance(raw_levels, list):
                        for raw_lvl in cast(list[Any], raw_levels):
                            if isinstance(raw_lvl, dict):
                                effort_val = cast(dict[str, Any], raw_lvl).get("effort")
                                if isinstance(effort_val, str) and effort_val:
                                    supported_levels.append(effort_val)

                    display_name = display_name_raw if isinstance(display_name_raw, str) and display_name_raw else slug
                    cached_models[slug] = {
                        "slug": slug,
                        "display_name": display_name,
                        "description": description_raw if isinstance(description_raw, str) else "",
                        "default_reasoning_level": default_level_raw if isinstance(default_level_raw, str) else None,
                        "supported_reasoning_levels": supported_levels,
                        "visibility": visibility_raw if isinstance(visibility_raw, str) else "list",
                        "priority": priority_raw if isinstance(priority_raw, int) else 999,
                    }
    except (OSError, ValueError):
        pass

    return defaults
