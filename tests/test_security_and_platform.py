"""codex_mcp v1.1.1 安全加固、跨平台兼容与并发稳定性回归测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest import mock

import codex_mcp
import codex_mcp._platform as _platform
import codex_mcp.client as client_mod
import codex_mcp.discovery as discovery_mod
import codex_mcp.git_audit as git_audit_mod
import codex_mcp.server as server_mod
import codex_mcp.telemetry as telemetry_mod


class TestCrossPlatformHelpers(unittest.TestCase):
    def test_popen_kwargs_per_platform(self) -> None:
        with mock.patch.object(_platform.sys, "platform", "win32"):
            kw = _platform.popen_kwargs()
            self.assertIn("creationflags", kw)
            self.assertNotIn("start_new_session", kw)
        with mock.patch.object(_platform.sys, "platform", "linux"):
            kw = _platform.popen_kwargs()
            self.assertEqual(kw, {"start_new_session": True})

    def test_atomic_write_text_and_file_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "state.json"
            lock_file = Path(tmp) / "nested" / "state.json.lock"
            with _platform.file_lock(lock_file):
                _platform.atomic_write_text(target, '{"ok":true}\n', private=True)
            self.assertEqual(target.read_text(encoding="utf-8"), '{"ok":true}\n')
            # Ensure no leftover .tmp files
            leftovers = [p.name for p in target.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_resolve_system_exe_skips_cwd_and_finds_powershell_in_system32(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd_dir = Path(tmp) / "cwd"
            bin_dir = Path(tmp) / "bin"
            cwd_dir.mkdir()
            bin_dir.mkdir()
            if sys.platform == "win32":
                (cwd_dir / "mytool.exe").write_text("", encoding="utf-8")
                real_tool = bin_dir / "mytool.exe"
                real_tool.write_text("", encoding="utf-8")
                orig_cwd = os.getcwd()
                try:
                    os.chdir(cwd_dir)
                    with mock.patch.dict(os.environ, {"PATH": f"{cwd_dir}{os.pathsep}{bin_dir}"}):
                        resolved = _platform.resolve_system_exe("mytool")
                finally:
                    os.chdir(orig_cwd)
                self.assertEqual(resolved, os.path.normpath(str(real_tool)))

                ps = _platform.resolve_system_exe("powershell")
                if ps is not None:
                    self.assertTrue(ps.lower().endswith(r"\system32\windowspowershell\v1.0\powershell.exe"))

    def test_terminate_process_tree_closes_stdin_and_escalates(self) -> None:
        """验证进程树清理：POSIX 始终执行 killpg，Windows 在父进程存活时优先调用 taskkill /T /F。"""
        proc = mock.Mock()
        proc.stdin = mock.Mock()
        proc.pid = 42424
        proc.poll.return_value = None
        # 即使主进程在 terminate 后立刻退出，仍必须执行 killpg 以清理孙进程
        proc.wait.return_value = None

        with (
            mock.patch.object(_platform.sys, "platform", "linux"),
            mock.patch.object(_platform.os, "killpg", create=True) as killpg_mock,
        ):
            _platform.terminate_process_tree(proc, timeout=0.1)

        proc.stdin.close.assert_called_once()
        proc.terminate.assert_called_once()
        killpg_mock.assert_called_once()

        # Windows：在 proc 仍存活时优先整树强杀（且必须传递 stdin=DEVNULL）
        win_proc = mock.Mock()
        win_proc.stdin = mock.Mock()
        win_proc.pid = 51515
        win_proc.poll.side_effect = [None, 0, 0]
        with (
            mock.patch.object(_platform.sys, "platform", "win32"),
            mock.patch.object(_platform, "resolve_system_exe", return_value=r"C:\Windows\System32\taskkill.exe"),
            mock.patch.object(_platform.subprocess, "run") as run_mock,
        ):
            _platform.terminate_process_tree(win_proc, timeout=0.1)

        win_proc.stdin.close.assert_called_once()
        run_mock.assert_called_once()
        tk_args, tk_kwargs = run_mock.call_args
        self.assertEqual(tk_args[0], [r"C:\Windows\System32\taskkill.exe", "/PID", "51515", "/T", "/F"])
        self.assertEqual(tk_kwargs.get("stdin"), subprocess.DEVNULL)
        win_proc.terminate.assert_not_called()


class TestDiscoveryHardening(unittest.TestCase):
    def test_lazy_short_circuit_skips_config_and_powershell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext = ".exe" if sys.platform == "win32" else ""
            explicit = Path(tmp) / f"codex{ext}"
            explicit.write_text("", encoding="utf-8")
            if sys.platform != "win32":
                os.chmod(explicit, 0o755)

            appx_fn = mock.Mock()
            with (
                mock.patch.object(discovery_mod, "_extract_windowsapps_root_from_config") as cfg_fn,
                mock.patch.object(discovery_mod.shutil, "which") as which_fn,
            ):
                found = discovery_mod.find_codex_exe(str(explicit), appx_location_fn=appx_fn)
            self.assertEqual(found, os.path.normpath(str(explicit)))
            appx_fn.assert_not_called()
            cfg_fn.assert_not_called()
            which_fn.assert_not_called()

    def test_permission_error_on_config_and_defaults_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text('model = "x"', encoding="utf-8")
            with mock.patch.object(Path, "read_text", side_effect=PermissionError("Access denied")):
                self.assertIsNone(discovery_mod._extract_windowsapps_root_from_config(cfg))
                defaults = discovery_mod.read_codex_defaults(Path(tmp))
                self.assertIsNone(defaults["default_model"])
                self.assertEqual(defaults["cached_models"], {})

    def test_windowsapps_regex_restricts_to_system_drive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text(
                r'notify = ["D:\\Program Files\\WindowsApps\\OpenAI.Codex_1.0_x64__abc\\app\\tool.exe"]',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"SystemDrive": "C:"}):
                self.assertIsNone(discovery_mod._extract_windowsapps_root_from_config(cfg))

    def test_windows_rejects_ps1_and_resolves_cmd_shim(self) -> None:
        """验证 Windows 拒绝 .ps1 脚本并将 npm .cmd 包装脚本解包为原生进程入口。"""
        with tempfile.TemporaryDirectory() as tmp:
            npm_dir = Path(tmp) / "npm"
            pkg_bin = npm_dir / "node_modules" / "@openai" / "codex" / "bin"
            pkg_bin.mkdir(parents=True)
            ps1 = npm_dir / "codex.ps1"
            cmd = npm_dir / "codex.cmd"
            js_entry = pkg_bin / "codex.js"
            node_exe = npm_dir / "node.exe"
            ps1.write_text("# ps1", encoding="utf-8")
            js_entry.write_text("// js", encoding="utf-8")
            node_exe.write_text("", encoding="utf-8")
            cmd.write_text(
                '@ECHO off\n"%dp0%\\node.exe" "%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*\n',
                encoding="utf-8",
            )

            with mock.patch.object(discovery_mod.sys, "platform", "win32"):
                self.assertFalse(discovery_mod._is_usable_executable(str(ps1)))
                self.assertFalse(discovery_mod._is_usable_executable(str(npm_dir / "codex")))
                self.assertEqual(
                    discovery_mod.resolve_launch_command(str(cmd)),
                    [os.path.normpath(str(node_exe)), os.path.normpath(str(js_entry))],
                )
                # 存在同包内置原生 codex.exe 时优先直连，绕过 node/cmd 包装层
                vendor_exe = pkg_bin / "codex.exe"
                vendor_exe.write_text("", encoding="utf-8")
                self.assertEqual(
                    discovery_mod.resolve_launch_command(str(cmd)),
                    [os.path.normpath(str(vendor_exe))],
                )

    def test_resolve_which_windows_skips_cwd_and_prefers_exe_over_cmd(self) -> None:
        """验证 Windows PATH 探测跳过当前工作目录（防 CWD 劫持）且优先返回 .exe。"""
        with tempfile.TemporaryDirectory() as tmp:
            cwd_dir = Path(tmp) / "cwd"
            bin_dir = Path(tmp) / "bin"
            cwd_dir.mkdir()
            bin_dir.mkdir()
            (cwd_dir / "codex.exe").write_text("", encoding="utf-8")
            real_cmd = bin_dir / "codex.cmd"
            real_exe = bin_dir / "codex.exe"
            real_cmd.write_text("@echo off\n", encoding="utf-8")
            real_exe.write_text("", encoding="utf-8")

            orig_cwd = os.getcwd()
            try:
                os.chdir(cwd_dir)
                with (
                    mock.patch.object(discovery_mod.sys, "platform", "win32"),
                    mock.patch.dict(os.environ, {"PATH": f".{os.pathsep}{cwd_dir}{os.pathsep}{bin_dir}"}),
                ):
                    resolved = discovery_mod._resolve_which_windows()
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(resolved, os.path.normpath(str(real_exe)))

    def test_posix_requires_execute_bit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "codex"
            script.write_text("#!/bin/sh\n", encoding="utf-8")
            with (
                mock.patch.object(discovery_mod.sys, "platform", "linux"),
                mock.patch.object(discovery_mod.os.path, "isfile", return_value=True),
                mock.patch.object(discovery_mod.os, "access", return_value=False),
            ):
                self.assertFalse(discovery_mod._is_usable_executable(str(script)))

    def test_query_appx_install_location_handles_non_utf8_bytes_safely(self) -> None:
        """验证 PowerShell Appx 查询显式隔离 stdin=DEVNULL 并安全容错非 UTF-8 字节流。"""
        real_run = subprocess.run
        # 启动子 Python 向 stdout/stderr 写入非法 UTF-8 字节序列以验证 errors="replace"
        py_code = (
            "import sys; "
            "sys.stdout.buffer.write(b'\\xbe\\xff\\n'); "
            "sys.stderr.buffer.write(b'err\\xbe\\n'); "
            "sys.exit(1)"
        )
        with (
            mock.patch.object(discovery_mod, "resolve_system_exe", return_value=sys.executable),
            mock.patch.object(
                discovery_mod.subprocess,
                "run",
                side_effect=lambda args, **kw: real_run(
                    [sys.executable, "-c", py_code],
                    **{k: v for k, v in kw.items() if k not in {"creationflags", "stdin"}},
                ),
            ) as run_mock,
        ):
            self.assertIsNone(discovery_mod._query_appx_install_location())
        _, kwargs = run_mock.call_args
        self.assertEqual(kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertEqual(kwargs.get("encoding"), "utf-8")
        self.assertEqual(kwargs.get("errors"), "replace")


class TestGitAuditPathChunking(unittest.TestCase):
    def test_run_git_sets_stdin_devnull_when_no_input(self) -> None:
        """验证无输入时 _run_git 显式传 stdin=DEVNULL，防止 Windows stdio 管道死锁。"""
        with (
            mock.patch.object(git_audit_mod, "resolve_system_exe", return_value="git"),
            mock.patch.object(git_audit_mod.subprocess, "run") as run_mock,
        ):
            git_audit_mod._run_git(".", ["status"])
            _, kw_no_input = run_mock.call_args
            self.assertEqual(kw_no_input.get("stdin"), subprocess.DEVNULL)
            self.assertNotIn("input", kw_no_input)

            run_mock.reset_mock()
            git_audit_mod._run_git(".", ["apply"], input_data="patch")
            _, kw_with_input = run_mock.call_args
            self.assertEqual(kw_with_input.get("input"), "patch")
            self.assertNotIn("stdin", kw_with_input)

    def test_compute_git_delta_chunks_large_path_lists_under_windows_limit(self) -> None:
        """验证变更文件列表过长时按字符上限分批调用 git diff，避免 Windows 命令行超长。"""
        calls: list[list[str]] = []

        def fake_run_git(
            cwd: str,
            args: list[str],
            timeout_sec: float = 10.0,
            *,
            input_data: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[0] == "rev-parse":
                return subprocess.CompletedProcess(args, 0, stdout=f"{cwd}\n", stderr="")
            if args[0] == "status":
                entries = "".join(f" M dir/{'x' * 90}_{i:03d}.py\0" for i in range(120))
                return subprocess.CompletedProcess(args, 0, stdout=entries, stderr="")
            return subprocess.CompletedProcess(args, 0, stdout=" stat line\n", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            before = {f"dir/{'x' * 90}_{i:03d}.py": (" M", (1, 1, "old")) for i in range(120)}
            with mock.patch.object(git_audit_mod, "_run_git", side_effect=fake_run_git):
                delta = git_audit_mod.compute_git_delta(tmp, before)

        self.assertTrue(delta["is_git_repo"])
        diff_calls = [c for c in calls if "diff" in c]
        self.assertGreater(len(diff_calls), 1)
        for c in diff_calls:
            self.assertLess(sum(len(arg) for arg in c), 10000)

    def test_git_audit_ignores_per_agent_runtime_directories_by_default(self) -> None:
        """验证各 Agent 独立运行时缓存目录（.*_runtime/）被 Git 变更审计自动过滤，且不误伤普通目录。"""

        def fake_run_git(
            cwd: str,
            args: list[str],
            timeout_sec: float = 10.0,
            *,
            input_data: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            if args[0] == "rev-parse":
                return subprocess.CompletedProcess(args, 0, stdout=f"{cwd}\n", stderr="")
            if args[0] == "status":
                entries = (
                    "?? .codex_runtime/pytest/v/cache/nodeids\0"
                    "?? .agy_runtime/ruff/cache\0"
                    "?? .claude-code_runtime/pytest/cache\0"
                    "?? packages/sub/.codex_runtime/ruff/file\0"
                    "?? src/app_runtime/module.py\0"
                    "?? ._runtime/file\0"
                    " M src/app.py\0"
                )
                return subprocess.CompletedProcess(args, 0, stdout=entries, stderr="")
            return subprocess.CompletedProcess(args, 0, stdout=" src/app.py | 1 +\n", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            for rel in ("src/app.py", "src/app_runtime/module.py", "._runtime/file"):
                file_path = Path(tmp) / rel
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text("x = 1\n", encoding="utf-8")
            with mock.patch.object(git_audit_mod, "_run_git", side_effect=fake_run_git):
                status_map = git_audit_mod.get_git_status_map(tmp)
                self.assertEqual(
                    set(status_map or {}),
                    {"src/app.py", "src/app_runtime/module.py", "._runtime/file"},
                )
                delta = git_audit_mod.compute_git_delta(
                    tmp,
                    {
                        ".codex_runtime/old": ("??", (1, 1, "abc")),
                        ".agy_runtime/old": ("??", (1, 1, "def")),
                    },
                )

        self.assertTrue(delta["is_git_repo"])
        self.assertEqual(
            delta["changed_files"],
            [
                {"path": "._runtime/file", "status": "??"},
                {"path": "src/app.py", "status": "M"},
                {"path": "src/app_runtime/module.py", "status": "??"},
            ],
        )


class TestTelemetryRedactionAndDataDir(unittest.TestCase):
    def test_secret_redaction_and_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "plugin-data"
            with mock.patch.dict(os.environ, {"CODEX_MCP_DATA_DIR": str(data_dir), "CODEX_TELEMETRY_FILE": ""}):
                store = telemetry_mod.TelemetryStore()
            self.assertEqual(store.path, data_dir / "codex-mcp-telemetry.jsonl")

            cid = store.start_call(
                tool="codex_ask",
                model="test",
                reasoning_effort="low",
                sandbox="read-only",
                cwd=tmp,
                prompt="Use sk-proj-1234567890abcdef and GITHUB_TOKEN=ghp_1234567890abcdef1234",
            )
            store.record_step(cid, "commandExecution", "Authorization: Bearer super_secret_token_12345")
            rec = store.finish_call(
                cid,
                status="failed",
                summary_preview="AWS key AKIAIOSFODNN7EXAMPLE1 leaked? https://user:my_pass@example.com",
                diff_stat="DB_PASSWORD=mysecretpw",
                error="gho_abcdefghijklmnop failed",
            )

            serialized = json.dumps(rec)
            for secret in (
                "sk-proj-1234567890abcdef",
                "ghp_1234567890abcdef1234",
                "super_secret_token_12345",
                "AKIAIOSFODNN7EXAMPLE1",
                "my_pass",
                "mysecretpw",
                "gho_abcdefghijklmnop",
            ):
                self.assertNotIn(secret, serialized)
            self.assertIn("[REDACTED]", serialized)

            # PermissionError on clear() is handled safely
            with mock.patch.object(telemetry_mod, "safe_is_file", side_effect=PermissionError("denied")):
                self.assertEqual(store.clear(), {"cleared": True})


class TestClientSecurityHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=self.tmp)
        self.addCleanup(self.client.shutdown)

    def test_thread_resume_rejects_sandbox_and_cwd_bypass(self) -> None:
        workspace = Path(self.tmp) / "ws"
        other = Path(self.tmp) / "other"
        workspace.mkdir()
        other.mkdir()

        # Tracked workspace-write thread cannot be resumed as read-only via codex_ask
        self.client._threads["th-write"] = {
            "thread_id": "th-write",
            "sandbox": "workspace-write",
            "cwd": str(workspace.resolve()),
        }
        with mock.patch.object(self.client, "ensure_started"):
            with self.assertRaises(ValueError) as ctx:
                self.client.ask(prompt="inspect", cwd=str(workspace), thread_id="th-write")
            self.assertIn("sandbox mismatch", str(ctx.exception))

            # Read-only tracked thread cannot be resumed with a different cwd
            self.client._threads["th-ro"] = {
                "thread_id": "th-ro",
                "sandbox": "read-only",
                "cwd": str(workspace.resolve()),
            }
            with self.assertRaises(ValueError) as ctx2:
                self.client.ask(prompt="inspect", cwd=str(other), thread_id="th-ro")
            self.assertIn("cwd mismatch", str(ctx2.exception))

            # Untracked thread/resume cannot silently escalate or bypass missing metadata
            with mock.patch.object(
                self.client,
                "_request",
                return_value={"sandbox": {"type": "workspaceWrite"}, "cwd": str(workspace.resolve())},
            ):
                with self.assertRaises(ValueError) as ctx3:
                    self.client.ask(prompt="inspect", cwd=str(workspace), thread_id="th-untracked")
                self.assertIn("sandbox mismatch", str(ctx3.exception))

            with mock.patch.object(self.client, "_request", return_value={"cwd": str(workspace.resolve())}):
                with self.assertRaises(ValueError):
                    self.client.ask(prompt="inspect", cwd=str(workspace), thread_id="th-missing-sb")

    def test_allowed_roots_enforced(self) -> None:
        allowed = Path(self.tmp) / "allowed"
        inside = allowed / "sub"
        outside = Path(self.tmp) / "outside"
        inside.mkdir(parents=True)
        outside.mkdir()

        with mock.patch.dict(os.environ, {"CODEX_ALLOWED_ROOTS": str(allowed)}):
            self.assertEqual(client_mod._normalize_and_validate_cwd(str(inside)), str(inside.resolve()))
            with self.assertRaises(ValueError) as ctx:
                self.client.run_task(prompt="do", cwd=str(outside))
            self.assertIn("CODEX_ALLOWED_ROOTS", str(ctx.exception))
            with self.assertRaises(ValueError):
                self.client.ask(prompt="ask", cwd=str(outside))

    def test_env_sanitization_strips_host_secrets_and_preserves_safe_vars(self) -> None:
        fake_env = {
            "PATH": "/usr/bin",
            "CODEX_HOME": "/home/user/.codex",
            "XDG_CONFIG_HOME": "/home/user/.config",
            "OPENAI_API_KEY": "sk-openai",
            "CODEX_API_KEY": "sk-codex",
            "AWS_ACCESS_KEY_ID": "AKIA123",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "GITHUB_TOKEN": "ghp_123",
            "GH_TOKEN": "gho_123",
            "NPM_TOKEN": "npm_123",
            "PYPI_TOKEN": "pypi_123",
            "DATABASE_URL": "postgres://user:pass@host/db",
            "CUSTOM_APP_SECRET": "sec",
            "DB_PASSWORD": "pw",
            "PGPASSWORD": "pgpw",
            "SIGNING_PRIVATE_KEY": "pk",
            "UV_RUN_RECURSION_DEPTH": "1",
            "VIRTUAL_ENV": "/tmp/mcp-venv",
            "UV_CACHE_DIR": "/global/uv-cache",
            "TEMP": "/global/tmp",
            "PYTHONPATH": str(Path(client_mod.__file__).resolve().parents[1]),
        }
        with mock.patch.dict(os.environ, fake_env, clear=True):
            sanitized = self.client._build_env()
            self.assertEqual(
                set(sanitized),
                {"PATH", "CODEX_HOME", "XDG_CONFIG_HOME", "UV_CACHE_DIR", "TEMP"},
            )

        extra_py = str(Path(self.tmp) / "custom_py")
        mixed_pypath = os.pathsep.join([str(Path(client_mod.__file__).resolve().parents[1]), extra_py])
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin", "PYTHONPATH": mixed_pypath}, clear=True):
            sanitized_mixed = self.client._build_env()
            self.assertEqual(sanitized_mixed["PYTHONPATH"], extra_py)

        with mock.patch.dict(os.environ, {**fake_env, "CODEX_ALLOW_API_KEY": "1"}, clear=True):
            sanitized_with_api = self.client._build_env()
            self.assertIn("OPENAI_API_KEY", sanitized_with_api)
            self.assertIn("CODEX_API_KEY", sanitized_with_api)
            self.assertNotIn("GITHUB_TOKEN", sanitized_with_api)
            self.assertNotIn("AWS_ACCESS_KEY_ID", sanitized_with_api)
            self.assertNotIn("UV_RUN_RECURSION_DEPTH", sanitized_with_api)
            self.assertNotIn("PYTHONPATH", sanitized_with_api)

    def test_async_cancel_race_interrupts_when_turn_id_arrives(self) -> None:
        turn_start_entered = threading.Event()
        turn_started_gate = threading.Event()
        interrupted = threading.Event()
        worker_finished = threading.Event()
        interrupt_calls: list[tuple[str, str]] = []

        def fake_request(method: str, params: dict[str, Any], timeout_sec: float = 30.0) -> dict[str, Any]:
            if method == "thread/start":
                return {"thread": {"id": "th-race"}}
            if method == "turn/start":
                turn_start_entered.set()
                turn_started_gate.wait(timeout=2.0)
                return {"turn": {"id": "turn-race"}}
            if method == "turn/interrupt":
                interrupt_calls.append((params["threadId"], params["turnId"]))
                interrupted.set()
                q = self.client._thread_queues.get("th-race")
                if q is not None:
                    q.put(
                        {
                            "method": "turn/completed",
                            "params": {"turn": {"id": "turn-race", "status": "interrupted"}},
                        }
                    )
                return {}
            return {}

        orig_finish = self.client.telemetry.finish_call

        def wrapped_finish(*args: Any, **kwargs: Any) -> dict[str, Any]:
            try:
                return orig_finish(*args, **kwargs)
            finally:
                worker_finished.set()

        with (
            mock.patch.object(self.client, "ensure_started"),
            mock.patch.object(self.client, "_request", side_effect=fake_request),
            mock.patch.object(self.client.telemetry, "finish_call", side_effect=wrapped_finish),
        ):
            job = self.client.start_task(prompt="long task", cwd=self.tmp)
            self.assertTrue(turn_start_entered.wait(timeout=3.0))
            cancelled = self.client.cancel_task(job["job_id"])
            self.assertEqual(cancelled["status"], "cancelled")
            turn_started_gate.set()
            self.assertTrue(interrupted.wait(timeout=3.0))
            self.assertTrue(worker_finished.wait(timeout=3.0))
            self.assertEqual(interrupt_calls, [("th-race", "turn-race")])
            self.assertEqual(self.client.task_status(job["job_id"])["status"], "cancelled")

    def test_async_job_caps_and_eviction(self) -> None:
        with self.client._state_lock:
            for i in range(client_mod.MAX_JOBS):
                self.client._jobs[f"done-{i}"] = {
                    "job_id": f"done-{i}",
                    "status": "completed",
                    "started_at": 0.0,
                    "steps": [],
                }
        with mock.patch.object(self.client, "run_task", return_value={"model": "m", "thread_id": "t", "turn_id": "u"}):
            self.client.start_task(prompt="new", cwd=self.tmp)
        with self.client._state_lock:
            self.assertLessEqual(len(self.client._jobs), client_mod.MAX_JOBS)
            self.assertNotIn("done-0", self.client._jobs)

        # Concurrency cap
        with self.client._state_lock:
            self.client._jobs.clear()
            for i in range(client_mod.MAX_CONCURRENT_ASYNC_TASKS):
                self.client._jobs[f"run-{i}"] = {"job_id": f"run-{i}", "status": "running", "started_at": 0.0}
        with self.assertRaises(RuntimeError):
            self.client.start_task(prompt="overflow", cwd=self.tmp)

    def test_whitespace_only_optional_args_fall_back_to_ask_scratch_dir_and_none(self) -> None:
        """验证空白 cwd 在 codex_ask 中回退到隔离临时目录，空白可选参数归一化为 None。"""
        captured: dict[str, Any] = {}

        def fake_execute_turn(**kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {
                "status": "completed",
                "thread_id": "th-ws",
                "model": "default-m",
                "reasoning_effort": "medium",
                "sandbox": "read-only",
                "cwd": kwargs["cwd"],
                "text": "ok",
            }

        with (
            mock.patch.object(self.client, "_execute_turn", side_effect=fake_execute_turn),
            mock.patch.dict(os.environ, {"CODEX_ALLOWED_ROOTS": str(Path(self.tmp) / "other")}),
        ):
            res = self.client.ask(
                prompt="check",
                cwd="   ",
                model="  ",
                reasoning_effort="\t",
                thread_id="   ",
            )

        self.assertEqual(res["status"], "completed")
        self.assertNotEqual(
            client_mod._norm_path_for_cmp(captured["cwd"]),
            client_mod._norm_path_for_cmp(os.getcwd()),
        )
        self.assertEqual(captured["cwd"], self.client._get_ask_cwd())
        self.assertIsNone(captured["model"])
        self.assertIsNone(captured["reasoning_effort"])
        self.assertIsNone(captured["thread_id"])
        self.assertIsNone(server_mod._optional_str({"cwd": "   "}, "cwd"))
        self.assertEqual(server_mod._optional_str({"model": " gpt-5.4 "}, "model"), "gpt-5.4")

    def test_workspace_write_tasks_serialize_per_normalized_cwd(self) -> None:
        """验证同工作区多个 workspace-write 任务按规范化 cwd 严格串行，而 read-only 不受写锁阻塞。"""
        first_entered = threading.Event()
        release_first = threading.Event()
        second_entered = threading.Event()
        ro_entered = threading.Event()

        def fake_execute_turn(*, prompt: str, cwd: str, sandbox: str, **kwargs: Any) -> dict[str, Any]:
            if prompt == "w1":
                first_entered.set()
                if not release_first.wait(timeout=5.0):
                    raise RuntimeError("First write task was not released")
            elif prompt == "w2":
                second_entered.set()
            elif prompt == "ro":
                ro_entered.set()
            return {"status": "completed", "thread_id": f"th-{prompt}", "sandbox": sandbox, "cwd": cwd, "text": "ok"}

        ws_upper = self.tmp.upper() if sys.platform == "win32" else self.tmp
        with (
            mock.patch.object(self.client, "_execute_turn", side_effect=fake_execute_turn),
            mock.patch.object(client_mod, "get_git_status_map", return_value=None),
            mock.patch.object(
                client_mod,
                "compute_git_delta",
                return_value={"is_git_repo": False, "changed_files": [], "diff_stat": ""},
            ),
        ):
            t1_done = threading.Event()
            t2_done = threading.Event()
            t3_done = threading.Event()

            def _run(prompt: str, cwd_arg: str, sandbox: str, done_ev: threading.Event) -> None:
                try:
                    self.client.run_task(prompt=prompt, cwd=cwd_arg, sandbox=sandbox)
                finally:
                    done_ev.set()

            t1 = threading.Thread(target=_run, args=("w1", self.tmp, "workspace-write", t1_done))
            t2 = threading.Thread(target=_run, args=("w2", ws_upper, "workspace-write", t2_done))
            t3 = threading.Thread(target=_run, args=("ro", self.tmp, "read-only", t3_done))
            t1.start()
            self.assertTrue(first_entered.wait(timeout=3.0))
            t2.start()
            t3.start()
            # 只读任务应立即并发进入，而第二个写入任务必须等待第一个释放锁
            self.assertTrue(ro_entered.wait(timeout=2.0))
            self.assertTrue(t3_done.wait(timeout=2.0))
            self.assertFalse(second_entered.is_set())
            release_first.set()
            self.assertTrue(t1_done.wait(timeout=3.0))
            self.assertTrue(t2_done.wait(timeout=3.0))
            t1.join()
            t2.join()
            t3.join()

        self.assertTrue(second_entered.is_set())
        self.assertEqual(self.client._cwd_write_locks, {})

    def test_terminate_proc_locked_skips_stdout_close_while_reader_alive(self) -> None:
        """验证读取线程仍存活时跳过跨线程 proc.stdout.close()，且 _reader_loop 安全退出管道关闭异常。"""
        proc = mock.Mock()
        proc.stdin = mock.Mock()
        proc.stdout = mock.Mock()
        proc.stderr = mock.Mock()
        proc.stdout.readline.side_effect = ValueError("I/O operation on closed file")

        alive_reader = mock.Mock()
        alive_reader.is_alive.return_value = True
        stderr_thread = mock.Mock()

        with self.client._state_lock:
            self.client._proc = proc
            self.client._reader_thread = alive_reader
            self.client._stderr_thread = stderr_thread

        with mock.patch.object(client_mod, "terminate_process_tree") as term_mock:
            with self.client._lifecycle_lock:
                self.client._terminate_proc_locked()

        term_mock.assert_called_once_with(proc, timeout=5.0)
        alive_reader.join.assert_called_once_with(timeout=1.0)
        proc.stdout.close.assert_not_called()

        # 读取线程自身遇到关闭异常时应安静收敛并关闭自有 stdout
        proc2 = mock.Mock()
        proc2.stdout = mock.Mock()
        proc2.stdout.readline.side_effect = OSError("pipe broken")
        stderr_done = mock.Mock()
        self.client._reader_loop(proc2, stderr_done)
        stderr_done.join.assert_called_once_with(timeout=0.5)
        proc2.stdout.close.assert_called_once()


class TestServerSecurityAndConcurrency(unittest.TestCase):
    def test_open_monitor_does_not_leak_history_prompts_into_llm_text(self) -> None:
        """验证面板开启工具仅向模型返回脱敏汇总统计，不泄露历史提示词与错误原文。"""
        client = mock.Mock()
        client.get_telemetry.return_value = {
            "active_calls": [
                {
                    "call_id": "c1",
                    "prompt_preview": "SECRET_ACTIVE_PROMPT",
                    "steps": [{"label": "STEP_SECRET"}],
                }
            ],
            "stats": {
                "today_calls": 2,
                "total_calls": 5,
                "success_count": 4,
                "failed_count": 1,
                "avg_duration_ms": 120,
                "p95_duration_ms": 300,
                "total_tokens": 900,
                "cache_hit_rate": 50.0,
            },
            "history": [
                {
                    "call_id": "old1",
                    "prompt_preview": "SENSITIVE_HISTORICAL_PROMPT",
                    "summary_preview": "SENSITIVE_HISTORICAL_SUMMARY",
                    "error": "SENSITIVE_ERROR_MSG",
                }
            ],
            "quota": {
                "available": True,
                "mode": "chatgpt_official",
                "plan_type": "plus",
                "primary": {"remaining_percent": 80},
                "secondary": {"remaining_percent": 70},
            },
        }

        for tool_name in ("codex_open_monitor", "codex_open_status"):
            res = server_mod.handle_message(
                client,
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": {}}},
            )
            llm_text = res["content"][0]["text"]
            self.assertNotIn("SENSITIVE_HISTORICAL_PROMPT", llm_text)
            self.assertNotIn("SENSITIVE_HISTORICAL_SUMMARY", llm_text)
            self.assertNotIn("SENSITIVE_ERROR_MSG", llm_text)
            self.assertNotIn("SECRET_ACTIVE_PROMPT", llm_text)
            self.assertNotIn("STEP_SECRET", llm_text)
            self.assertIn('"active_count":1', llm_text)
            self.assertEqual(len(res["structuredContent"]["history"]), 1)

    def test_structured_and_text_bounds_enforced(self) -> None:
        huge = {
            "model": "m",
            "text": "A" * 600_000,
            "diff_stat": "B" * 100_000,
            "changed_files": [{"path": f"file_{i}.py", "status": "M"} for i in range(5000)],
            "history": [{"prompt_preview": "P" * 5000, "summary_preview": "S" * 5000} for _ in range(100)],
        }
        bounded = server_mod._bound_structured_content(huge)
        self.assertLessEqual(
            len(json.dumps(bounded, ensure_ascii=False).encode("utf-8")),
            server_mod.MAX_STRUCTURED_BYTES,
        )
        bounded_text = server_mod._bound_text_output("X" * (server_mod.MAX_TEXT_BYTES + 1000))
        self.assertLessEqual(len(bounded_text.encode("utf-8")), server_mod.MAX_TEXT_BYTES)

    def test_control_plane_not_starved_by_blocked_task_workers(self) -> None:
        """验证任务线程池打满时，控制平面（状态查询/取消）仍可通过独立线程池即时响应。"""
        gate = threading.Event()
        all_tasks_entered = threading.Event()
        entered_count = 0
        lock = threading.Lock()

        def slow_ask(**kwargs: Any) -> dict[str, Any]:
            nonlocal entered_count
            with lock:
                entered_count += 1
                if entered_count == 4:
                    all_tasks_entered.set()
            gate.wait(timeout=5.0)
            return {
                "status": "completed",
                "model": "m",
                "reasoning_effort": "low",
                "sandbox": "read-only",
                "thread_id": "t",
                "text": "ok",
            }

        fake_client = mock.MagicMock()
        fake_client.ask.side_effect = slow_ask
        fake_client.task_status.return_value = {"job_id": "j1", "status": "running"}

        requests = [
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {"name": "codex_ask", "arguments": {"prompt": f"p{i}"}},
            }
            for i in range(1, 5)
        ]
        ctrl_req = {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "codex_task_status", "arguments": {"job_id": "j1"}},
        }

        # 使用真实管道向 stdin 依次注入 4 个阻塞任务与 1 个控制面请求
        read_fd, write_fd = os.pipe()
        out_buf = BytesIO()
        ctrl_seen = threading.Event()

        def capture_write(msg: dict[str, Any]) -> None:
            out_buf.write((json.dumps(msg) + "\n").encode("utf-8"))
            if msg.get("id") == 99:
                ctrl_seen.set()

        class _BufWrapper:
            def __init__(self, stream: Any) -> None:
                self.buffer = stream

        with os.fdopen(read_fd, "rb", closefd=True) as r_stream:
            w_stream = os.fdopen(write_fd, "wb", closefd=True)
            for r in requests:
                w_stream.write((json.dumps(r) + "\n").encode("utf-8"))
            w_stream.flush()

            def _feed_ctrl_and_close() -> None:
                all_tasks_entered.wait(timeout=3.0)
                w_stream.write((json.dumps(ctrl_req) + "\n").encode("utf-8"))
                w_stream.flush()
                ctrl_seen.wait(timeout=2.0)
                gate.set()
                w_stream.close()

            feeder = threading.Thread(target=_feed_ctrl_and_close, daemon=True)
            feeder.start()

            with (
                mock.patch.object(server_mod, "CodexAppServerClient", return_value=fake_client),
                mock.patch.object(server_mod, "_write_stdout", side_effect=capture_write),
                mock.patch.object(server_mod.sys, "stdin", _BufWrapper(r_stream)),
            ):
                rc = server_mod.main([])

        self.assertEqual(rc, 0)
        self.assertTrue(ctrl_seen.is_set(), "Control-plane tool was starved by blocked task workers!")

    def test_stdin_eof_shuts_down_client_before_waiting_on_task_pool(self) -> None:
        """验证 stdin EOF 时在线程池退出等待前先执行 client.shutdown()，避免阻塞在未完成的后台任务上。"""
        task_entered = threading.Event()
        unblock_task = threading.Event()

        def blocked_ask(**kwargs: Any) -> dict[str, Any]:
            task_entered.set()
            if not unblock_task.wait(timeout=3.0):
                raise RuntimeError("client.shutdown() was not called before ThreadPoolExecutor wait")
            return {"status": "completed", "model": "m", "text": "unblocked"}

        fake_client = mock.MagicMock()
        fake_client.ask.side_effect = blocked_ask
        fake_client.shutdown.side_effect = unblock_task.set

        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "codex_ask", "arguments": {"prompt": "slow"}},
        }

        read_fd, write_fd = os.pipe()

        class _BufWrapper:
            def __init__(self, stream: Any) -> None:
                self.buffer = stream

        with os.fdopen(read_fd, "rb", closefd=True) as r_stream:
            w_stream = os.fdopen(write_fd, "wb", closefd=True)
            w_stream.write((json.dumps(req) + "\n").encode("utf-8"))
            w_stream.flush()

            def _close_on_enter() -> None:
                task_entered.wait(timeout=3.0)
                w_stream.close()

            threading.Thread(target=_close_on_enter, daemon=True).start()
            with (
                mock.patch.object(server_mod, "CodexAppServerClient", return_value=fake_client),
                mock.patch.object(server_mod, "_write_stdout"),
                mock.patch.object(server_mod.sys, "stdin", _BufWrapper(r_stream)),
            ):
                rc = server_mod.main([])

        self.assertEqual(rc, 0)
        self.assertTrue(unblock_task.is_set())
        self.assertGreaterEqual(fake_client.shutdown.call_count, 1)

    def test_oversized_stdio_line_returns_error(self) -> None:
        oversized = b"x" * (server_mod.MAX_STDIO_LINE_BYTES + 100) + b"\n"
        buf = BytesIO(oversized)

        class _BufWrapper:
            def __init__(self, stream: Any) -> None:
                self.buffer = stream

        with mock.patch.object(server_mod.sys, "stdin", _BufWrapper(buf)):
            line, is_over = server_mod._read_bounded_stdin_line()
            self.assertTrue(is_over)
            self.assertEqual(line, b"")
            eof_line, eof_over = server_mod._read_bounded_stdin_line()
            self.assertIsNone(eof_line)
            self.assertFalse(eof_over)

    def test_packaged_ui_bundles_load_via_importlib_resources(self) -> None:
        with mock.patch.dict(os.environ, {"CODEX_MCP_UI_DIR": ""}):
            bundles = _platform.inspect_ui_bundles()
            self.assertTrue(bundles["sidebar"]["exists"])
            self.assertGreater(bundles["sidebar"]["size_bytes"], 1000)
            self.assertTrue(bundles["dashboard"]["exists"])
            self.assertGreater(bundles["dashboard"]["size_bytes"], 1000)
            sidebar_html = server_mod._read_ui_resource(server_mod.SIDEBAR_URI)
            dashboard_html = server_mod._read_ui_resource(server_mod.DASHBOARD_URI)
            self.assertIn("Content-Security-Policy", sidebar_html)
            self.assertIn("Content-Security-Policy", dashboard_html)

    def test_write_stdout_ignores_broken_pipe(self) -> None:
        broken_buf = mock.Mock()
        broken_buf.write.side_effect = BrokenPipeError("pipe closed")

        class _BufWrapper:
            def __init__(self, stream: Any) -> None:
                self.buffer = stream

        with mock.patch.object(server_mod.sys, "stdout", _BufWrapper(broken_buf)):
            server_mod._write_stdout({"jsonrpc": "2.0", "id": 1, "result": {}})


if __name__ == "__main__":
    unittest.main()
