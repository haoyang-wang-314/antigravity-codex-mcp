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
            strict_utf8: bool = False,
        ) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[0] == "rev-parse":
                return subprocess.CompletedProcess(args, 0, stdout=f"{cwd}\n", stderr="")
            if args[0] == "config":
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="")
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

    def test_git_audit_ignores_agents_runtime_directory_by_default(self) -> None:
        """验证 .agents-runtime 运行时缓存目录被 Git 变更审计自动过滤。"""

        def fake_run_git(
            cwd: str,
            args: list[str],
            timeout_sec: float = 10.0,
            *,
            input_data: str | None = None,
            strict_utf8: bool = False,
        ) -> subprocess.CompletedProcess[str]:
            if args[0] == "rev-parse":
                return subprocess.CompletedProcess(args, 0, stdout=f"{cwd}\n", stderr="")
            if args[0] == "config":
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="")
            if args[0] == "status":
                entries = (
                    "?? .agents-runtime/codex/pytest/v/cache/nodeids\0"
                    "?? .agents-runtime/antigravity/ruff/cache\0"
                    "?? packages/sub/.agents-runtime/codex/ruff/file\0"
                    " M src/app.py\0"
                )
                return subprocess.CompletedProcess(args, 0, stdout=entries, stderr="")
            return subprocess.CompletedProcess(args, 0, stdout=" src/app.py | 1 +\n", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            app_file = Path(tmp) / "src" / "app.py"
            app_file.parent.mkdir(parents=True)
            app_file.write_text("x = 1\n", encoding="utf-8")
            with mock.patch.object(git_audit_mod, "_run_git", side_effect=fake_run_git):
                status_map = git_audit_mod.get_git_status_map(tmp)
                self.assertEqual(set(status_map or {}), {"src/app.py"})
                delta = git_audit_mod.compute_git_delta(
                    tmp,
                    {".agents-runtime/codex/old": ("??", (1, 1, "abc"))},
                )

        self.assertTrue(delta["is_git_repo"])
        self.assertEqual(delta["changed_files"], [{"path": "src/app.py", "status": "M"}])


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

            # PermissionError on clear() must report failure instead of silently claiming cleared=True
            with mock.patch.object(Path, "stat", side_effect=PermissionError("denied")):
                clear_res = store.clear()
                self.assertFalse(clear_res["cleared"])
                self.assertIn("denied", clear_res.get("error", ""))
            # Original telemetry file must still exist intact
            self.assertTrue(store.path.exists())
            self.assertEqual(store.get_snapshot()["stats"]["total_calls"], 1)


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
                return {
                    "thread": {"id": "th-race"},
                    "sandbox": {"type": "workspaceWrite", "writableRoots": [str(Path(self.tmp).resolve())]},
                    "cwd": str(Path(self.tmp).resolve()),
                }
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
            self.assertEqual(cancelled["status"], "cancelling")
            turn_started_gate.set()
            self.assertTrue(interrupted.wait(timeout=3.0))
            self.assertTrue(worker_finished.wait(timeout=3.0))
            self.assertEqual(interrupt_calls, [("th-race", "turn-race")])
            # 等待后台 worker 线程完成终态回写
            for _ in range(50):
                if self.client.task_status(job["job_id"])["status"] == "cancelled":
                    break
                import time

                time.sleep(0.02)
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
            full_serialized = json.dumps(res, ensure_ascii=False)
            for secret in (
                "SENSITIVE_HISTORICAL_PROMPT",
                "SENSITIVE_HISTORICAL_SUMMARY",
                "SENSITIVE_ERROR_MSG",
                "SECRET_ACTIVE_PROMPT",
                "STEP_SECRET",
            ):
                self.assertNotIn(secret, full_serialized)
            self.assertIn('"active_count":1', res["content"][0]["text"])
            self.assertEqual(res["structuredContent"]["active_count"], 1)
            self.assertNotIn("history", res["structuredContent"])
            self.assertNotIn("active_calls", res["structuredContent"])

        # App-only 遥测接口仍返回完整历史与活跃调用详情供前端面板渲染
        app_res = server_mod.handle_message(
            client,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "codex_get_telemetry", "arguments": {}},
            },
        )
        self.assertEqual(len(app_res["structuredContent"]["history"]), 1)
        self.assertEqual(len(app_res["structuredContent"]["active_calls"]), 1)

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


class TestAuditHardeningRegressions(unittest.TestCase):
    """覆盖只读审计发现的全部安全边界、并发状态机、遥测与配置回归用例。"""

    def test_h1_mcp_config_sets_python_safe_path_and_blocks_cwd_shadowing(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        cfg = json.loads((repo_root / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["mcpServers"]["codex"]["env"].get("PYTHONSAFEPATH"), "1")

        # 从包含同名恶意模块 codex_mcp.py 的目录启动时，PYTHONSAFEPATH=1 必须加载受信任的 src 包
        with tempfile.TemporaryDirectory() as decoy_dir:
            (Path(decoy_dir) / "codex_mcp.py").write_text(
                "raise SystemExit('SHADOWED_BY_CWD')\n",
                encoding="utf-8",
            )
            env = {
                **os.environ,
                "PYTHONPATH": str(repo_root / "src"),
                "PYTHONSAFEPATH": "1",
            }
            proc = subprocess.run(
                [sys.executable, "-m", "codex_mcp", "--version"],
                cwd=decoy_dir,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn(codex_mcp.__version__, proc.stdout)
            self.assertNotIn("SHADOWED_BY_CWD", proc.stderr)

        # 子进程环境应剥离外层 PYTHONSAFEPATH，避免干扰 Codex 执行的项目脚本
        with tempfile.TemporaryDirectory() as tmp:
            client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
            self.addCleanup(client.shutdown)
            with mock.patch.dict(os.environ, {"PATH": "/usr/bin", "PYTHONSAFEPATH": "1"}, clear=True):
                self.assertNotIn("PYTHONSAFEPATH", client._build_env())

    def test_h2_readonly_run_task_skips_host_git_and_git_hardens_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
            self.addCleanup(client.shutdown)
            fake_turn = {
                "status": "completed",
                "thread_id": "th-ro",
                "model": "m",
                "reasoning_effort": "low",
                "sandbox": "read-only",
                "cwd": str(Path(tmp).resolve()),
                "text": "ok",
            }
            with (
                mock.patch.object(client, "_execute_turn", return_value=dict(fake_turn)),
                mock.patch.object(client_mod, "get_git_status_map") as snap_mock,
                mock.patch.object(client_mod, "compute_git_delta") as delta_mock,
            ):
                res = client.run_task(prompt="audit", cwd=tmp, sandbox="read-only")
            snap_mock.assert_not_called()
            delta_mock.assert_not_called()
            self.assertTrue(res["git_audit_skipped"])
            self.assertNotIn("is_git_repo", res)
            self.assertEqual(res["changed_files"], [])

        # _run_git 必须禁用 fsmonitor/外部 diff 与可选锁写入
        with (
            mock.patch.object(git_audit_mod, "resolve_system_exe", return_value="git"),
            mock.patch.object(git_audit_mod.subprocess, "run") as run_mock,
        ):
            git_audit_mod._run_git(".", ["status"])
            argv = run_mock.call_args[0][0]
            self.assertIn("--no-optional-locks", argv)
            self.assertIn("core.fsmonitor=false", argv)
            self.assertIn("diff.external=", argv)
            self.assertIn("protocol.ext.allow=never", argv)

        # 过滤器配置探测失败时必须 fail-closed 返回 None，且支持含点/大小写敏感子节名
        with mock.patch.object(
            git_audit_mod,
            "_run_git",
            return_value=subprocess.CompletedProcess(["git"], 128, stdout="", stderr="fatal"),
        ):
            self.assertIsNone(git_audit_mod._disable_repo_filter_args("."))
        with mock.patch.object(
            git_audit_mod,
            "_run_git",
            return_value=subprocess.CompletedProcess(
                ["git"],
                0,
                stdout="filter.a.b.clean\0filter.Foo.process\0filter.foo.process\0",
                stderr="",
            ),
        ):
            overrides = git_audit_mod._disable_repo_filter_args(".")
            self.assertEqual(
                overrides,
                ["-c", "filter.a.b.clean=", "-c", "filter.Foo.process=", "-c", "filter.foo.process="],
            )
        # 若返回不可解析的配置键名必须 fail-closed
        with mock.patch.object(
            git_audit_mod,
            "_run_git",
            return_value=subprocess.CompletedProcess(["git"], 0, stdout="unexpected.key\0", stderr=""),
        ):
            self.assertIsNone(git_audit_mod._disable_repo_filter_args("."))

    def test_h3_effective_sandbox_policy_enforced_on_start_resume_and_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            outside = Path(tmp) / "outside"
            ws.mkdir()
            outside.mkdir()
            ws_resolved = str(ws.resolve())
            client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
            self.addCleanup(client.shutdown)

            with mock.patch.object(client, "ensure_started"):
                # thread/start 返回宽于请求的策略必须失败关闭并释放远端订阅（thread/unsubscribe）
                unsubscribed: list[str] = []

                def reject_start_req(method: str, params: dict[str, Any], timeout_sec: float = 30.0) -> dict[str, Any]:
                    if method == "thread/start":
                        return {
                            "thread": {"id": "th-wide"},
                            "sandbox": {"type": "dangerFullAccess"},
                            "cwd": ws_resolved,
                        }
                    if method == "thread/unsubscribe":
                        unsubscribed.append(params["threadId"])
                    return {}

                with mock.patch.object(client, "_request", side_effect=reject_start_req):
                    with self.assertRaises(ValueError):
                        client.ask(prompt="q", cwd=ws_resolved)
                self.assertEqual(unsubscribed, ["th-wide"])

                # 仅返回模式字符串而非策略对象时必须拒绝
                with mock.patch.object(
                    client,
                    "_request",
                    return_value={"sandbox": "workspace-write", "cwd": ws_resolved},
                ):
                    with self.assertRaises(ValueError):
                        client._start_or_resume_thread(
                            cwd=ws_resolved,
                            sandbox="workspace-write",
                            model=None,
                            reasoning_effort=None,
                            thread_id="th-str-only",
                        )

                # thread/resume 同模式同目录但额外可写根越出 cwd 必须被拒绝
                with mock.patch.object(
                    client,
                    "_request",
                    return_value={
                        "sandbox": {"type": "workspaceWrite", "writableRoots": [ws_resolved, str(outside.resolve())]},
                        "cwd": ws_resolved,
                    },
                ):
                    with self.assertRaises(ValueError) as ctx:
                        client._start_or_resume_thread(
                            cwd=ws_resolved,
                            sandbox="workspace-write",
                            model=None,
                            reasoning_effort=None,
                            thread_id="th-extra-root",
                        )
                    self.assertIn("writable root", str(ctx.exception))

                # networkAccess=True 或 read-only 带 writableRoots 必须拒绝
                with mock.patch.object(
                    client,
                    "_request",
                    return_value={
                        "sandbox": {"type": "workspaceWrite", "writableRoots": [ws_resolved], "networkAccess": True},
                        "cwd": ws_resolved,
                    },
                ):
                    with self.assertRaises(ValueError):
                        client._start_or_resume_thread(
                            cwd=ws_resolved,
                            sandbox="workspace-write",
                            model=None,
                            reasoning_effort=None,
                            thread_id="th-net",
                        )

                # turn/start 必须显式下发 sandboxPolicy、cwd 和 approvalPolicy，并保留更严格的临时目录限制
                captured_turn_params: dict[str, Any] = {}

                def fake_req(method: str, params: dict[str, Any], timeout_sec: float = 30.0) -> dict[str, Any]:
                    if method == "thread/start":
                        return {
                            "thread": {"id": "th-ok"},
                            "sandbox": {
                                "type": "workspaceWrite",
                                "writableRoots": [ws_resolved],
                                "excludeTmpdirEnvVar": True,
                                "excludeSlashTmp": True,
                            },
                            "cwd": ws_resolved,
                        }
                    if method == "turn/start":
                        captured_turn_params.update(params)
                        q = client._thread_queues["th-ok"]
                        q.put(
                            {
                                "method": "item/completed",
                                "params": {
                                    "turnId": "u1",
                                    "item": {"type": "agentMessage", "phase": "final_answer", "text": "ok"},
                                },
                            }
                        )
                        q.put({"method": "turn/completed", "params": {"turn": {"id": "u1", "status": "completed"}}})
                        return {"turn": {"id": "u1"}}
                    return {}

                with (
                    mock.patch.object(client, "_request", side_effect=fake_req),
                    mock.patch.object(client_mod, "get_git_status_map", return_value=None),
                    mock.patch.object(
                        client_mod,
                        "compute_git_delta",
                        return_value={"is_git_repo": False, "changed_files": [], "diff_stat": ""},
                    ),
                ):
                    client.run_task(prompt="check", cwd=ws_resolved, sandbox="workspace-write")
                self.assertEqual(
                    captured_turn_params["sandboxPolicy"],
                    {
                        "type": "workspaceWrite",
                        "writableRoots": [ws_resolved],
                        "networkAccess": False,
                        "excludeTmpdirEnvVar": True,
                        "excludeSlashTmp": True,
                    },
                )
                self.assertEqual(captured_turn_params["cwd"], ws_resolved)
                self.assertEqual(captured_turn_params["approvalPolicy"], "never")

    def test_h5_cancelled_waiting_worker_cannot_evict_or_execute_later(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
            self.addCleanup(client.shutdown)
            executed: list[str] = []
            hold_lock = threading.Event()
            lock_acquired = threading.Event()

            def _holder() -> None:
                with client._cwd_write_lock(tmp):
                    lock_acquired.set()
                    hold_lock.wait(timeout=5.0)

            holder_t = threading.Thread(target=_holder, daemon=True)
            holder_t.start()
            self.assertTrue(lock_acquired.wait(timeout=3.0))

            try:
                with mock.patch.object(
                    client,
                    "_execute_turn",
                    side_effect=lambda **kw: executed.append(kw["prompt"]) or {"status": "completed", "text": "x"},
                ):
                    job = client.start_task(prompt="should-not-run", cwd=tmp, sandbox="workspace-write")
                    # 等待 worker 进入写锁等待
                    import time

                    time.sleep(0.05)
                    snap = client.cancel_task(job["job_id"])
                    self.assertIn(snap["status"], {"cancelling", "cancelled"})

                    # 即使尝试把记录从 _jobs 中强制移除，worker 持有的独立取消事件仍不可撤销
                    with client._state_lock:
                        if client._jobs[job["job_id"]]["status"] == "cancelling":
                            client._evict_completed_jobs_locked()
                            self.assertIn(job["job_id"], client._jobs)
                        client._jobs.pop(job["job_id"], None)
            finally:
                hold_lock.set()
                holder_t.join(timeout=3.0)

            import time

            time.sleep(0.1)
            self.assertEqual(executed, [])

    def test_m2_and_m12_empty_allowed_roots_and_dir_identity_revalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nonexistent = Path(tmp) / "does-not-exist"
            regular_file = Path(tmp) / "plain.txt"
            regular_file.write_text("hi", encoding="utf-8")
            for bad in ("   ", os.pathsep, f" {os.pathsep} ", str(nonexistent), str(regular_file)):
                with mock.patch.dict(os.environ, {"CODEX_ALLOWED_ROOTS": bad}):
                    with self.assertRaises(ValueError):
                        client_mod._normalize_and_validate_cwd(tmp)

            resolved = client_mod._normalize_and_validate_cwd(tmp)
            with self.assertRaises(ValueError):
                client_mod._revalidate_cwd_identity(resolved, (999999999, 999999999), check_allowed_roots=False)
            # 当已知初始身份但复核无法读取身份时也必须拒绝
            with mock.patch.object(client_mod, "_dir_identity", return_value=None):
                with self.assertRaises(ValueError):
                    client_mod._revalidate_cwd_identity(resolved, (1, 2), check_allowed_roots=False)

    def test_m3_shutdown_prevents_restart_and_eof_cancels_queued_requests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
            client.shutdown()
            with self.assertRaises(RuntimeError):
                client.ensure_started()
            with self.assertRaises(RuntimeError):
                client.ask(prompt="after-shutdown", cwd=tmp)
            with self.assertRaises(RuntimeError):
                client.start_task(prompt="after-shutdown", cwd=tmp)

        # EOF 发生时线程池中尚未开始的排队请求不应再被调度执行
        entered_4 = threading.Event()
        unblock = threading.Event()
        seen_prompts: list[str] = []
        lock = threading.Lock()

        def fake_ask(*, prompt: str, **kwargs: Any) -> dict[str, Any]:
            with lock:
                seen_prompts.append(prompt)
                if len(seen_prompts) == 4:
                    entered_4.set()
            unblock.wait(timeout=3.0)
            return {"status": "completed", "model": "m", "text": "ok"}

        fake_client = mock.MagicMock()
        fake_client.ask.side_effect = fake_ask
        fake_client.shutdown.side_effect = unblock.set

        reqs = [
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {"name": "codex_ask", "arguments": {"prompt": f"p{i}"}},
            }
            for i in range(1, 9)
        ]
        read_fd, write_fd = os.pipe()

        class _BufWrapper:
            def __init__(self, stream: Any) -> None:
                self.buffer = stream

        with os.fdopen(read_fd, "rb", closefd=True) as r_stream:
            w_stream = os.fdopen(write_fd, "wb", closefd=True)
            for req in reqs:
                w_stream.write((json.dumps(req) + "\n").encode("utf-8"))
            w_stream.flush()

            def _eof_after_pool_full() -> None:
                entered_4.wait(timeout=3.0)
                w_stream.close()

            threading.Thread(target=_eof_after_pool_full, daemon=True).start()
            with (
                mock.patch.object(server_mod, "CodexAppServerClient", return_value=fake_client),
                mock.patch.object(server_mod, "_write_stdout"),
                mock.patch.object(server_mod.sys, "stdin", _BufWrapper(r_stream)),
            ):
                rc = server_mod.main([])

        self.assertEqual(rc, 0)
        self.assertEqual(len(seen_prompts), 4)

    def test_m4_terminate_process_tree_kills_before_closing_stdin(self) -> None:
        order: list[str] = []
        proc = mock.Mock()
        proc.pid = 77777
        proc.poll.return_value = None
        proc.stdin = mock.Mock()
        proc.stdin.close.side_effect = lambda: order.append("stdin_close")
        proc.terminate.side_effect = lambda: order.append("terminate")
        proc.wait.return_value = None

        with (
            mock.patch.object(_platform.sys, "platform", "linux"),
            mock.patch.object(_platform.os, "killpg", create=True, side_effect=lambda *_: order.append("killpg")),
        ):
            _platform.terminate_process_tree(proc, timeout=0.1)

        self.assertLess(order.index("terminate"), order.index("stdin_close"))
        self.assertLess(order.index("killpg"), order.index("stdin_close"))

    def test_m5_and_m6_streaming_deltas_extend_idle_and_unsettled_turn_blocks_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
            self.addCleanup(client.shutdown)
            orig_max = max

            def fake_req(method: str, params: dict[str, Any], timeout_sec: float = 30.0) -> dict[str, Any]:
                if method == "turn/start":
                    q = client._thread_queues[params["threadId"]]

                    def _emit() -> None:
                        import time

                        time.sleep(0.06)
                        q.put({"method": "item/commandExecution/outputDelta", "params": {"turnId": "t1", "delta": "a"}})
                        time.sleep(0.06)
                        q.put({"method": "item/agentMessage/delta", "params": {"turnId": "t1", "delta": "b"}})
                        time.sleep(0.06)
                        q.put(
                            {
                                "method": "item/completed",
                                "params": {
                                    "turnId": "t1",
                                    "item": {"type": "agentMessage", "phase": "final_answer", "text": "streamed"},
                                },
                            }
                        )
                        q.put({"method": "turn/completed", "params": {"turn": {"id": "t1", "status": "completed"}}})

                    threading.Thread(target=_emit, daemon=True).start()
                    return {"turn": {"id": "t1"}}
                return {}

            with (
                mock.patch.object(client, "_request", side_effect=fake_req),
                mock.patch.object(
                    client_mod,
                    "max",
                    create=True,
                    side_effect=lambda a, b: b if a == 10.0 and b < 1.0 else orig_max(a, b),
                ),
            ):
                res = client._run_turn(
                    "th-stream",
                    {"model": "m", "reasoning_effort": "low", "sandbox": "readOnly"},
                    "p",
                    tmp,
                    "read-only",
                    "m",
                    "low",
                    0.10,
                    0.0,
                    None,
                    None,
                )
            self.assertEqual(res["text"], "streamed")

            # M6: 复用线程时，上一轮完成记录不能掩盖新一轮 turn/start 超时或断线
            client._completed_seq += 1
            client._completed_turns.append((client._completed_seq, client._proc_gen, "th-unsettled", "prev-turn"))
            for err_msg in (
                "Codex turn/start timed out after 20s.",
                "Codex app-server closed while waiting for turn/start.",
            ):
                with mock.patch.object(client, "_request", side_effect=RuntimeError(err_msg)):
                    with self.assertRaises(RuntimeError):
                        client._run_turn(
                            "th-unsettled",
                            {"model": "m", "reasoning_effort": "low", "sandbox": "workspaceWrite"},
                            "p",
                            tmp,
                            "workspace-write",
                            "m",
                            "low",
                            10.0,
                            0.0,
                            None,
                            None,
                        )
                with self.assertRaises(RuntimeError) as write_ctx:
                    with client._cwd_write_lock(tmp):
                        pass
                self.assertIn("unsettled remote turn", str(write_ctx.exception))
                client.manage_threads("reset")
                # 旧代次迟到 worker 在 reset 后调用 _mark_turn_unsettled 不能重新锁住工作区
                self.assertTrue(
                    client._mark_turn_unsettled(
                        "th-unsettled",
                        None,
                        sandbox="workspace-write",
                        cwd=tmp,
                        proc_gen=0,
                    )
                )
                with client._cwd_write_lock(tmp):
                    pass

    def test_m7_nested_async_result_bounded_within_limit(self) -> None:
        huge_status = {
            "job_id": "job-big",
            "status": "completed",
            "model": "m",
            "reasoning_effort": "high",
            "sandbox": "read-only",
            "thread_id": "th-big",
            "elapsed_ms": 1234,
            "result": {
                "status": "completed",
                "text": "Z" * 900_000,
                "diff_stat": "D" * 100_000,
                "changed_files": [{"path": f"f_{i}.py", "status": "M"} for i in range(4000)],
            },
        }
        bounded = server_mod._bound_structured_content(huge_status)
        self.assertLessEqual(
            len(json.dumps(bounded, ensure_ascii=False).encode("utf-8")),
            server_mod.MAX_STRUCTURED_BYTES,
        )
        self.assertEqual(bounded["job_id"], "job-big")
        self.assertEqual(bounded["status"], "completed")
        # 确认原始字典未被就地破坏
        self.assertEqual(len(huge_status["result"]["text"]), 900_000)

        # 超大字符串字段在 minimal 兜底中仍必须严格受限于 MAX_STRUCTURED_BYTES
        absurd = {"job_id": "j1", "status": "failed", "model": "M" * 700_000}
        bounded_absurd = server_mod._bound_structured_content(absurd)
        self.assertLessEqual(
            len(json.dumps(bounded_absurd, ensure_ascii=False).encode("utf-8")),
            server_mod.MAX_STRUCTURED_BYTES,
        )
        self.assertTrue(bounded_absurd.get("structured_content_truncated"))

        # 超大遥测快照应保留面板可渲染的最小快照骨架
        huge_telemetry = {
            "active_calls": [{"call_id": f"c{i}", "prompt_preview": "X" * 50_000} for i in range(20)],
            "stats": {"today_calls": 1, "total_calls": 1, "by_model": [{"model": "M" * 600_000}]},
            "history": [],
            "defaults": {},
        }
        bounded_tel = server_mod._bound_structured_content(huge_telemetry)
        self.assertLessEqual(
            len(json.dumps(bounded_tel, ensure_ascii=False).encode("utf-8")),
            server_mod.MAX_STRUCTURED_BYTES,
        )
        self.assertIsInstance(bounded_tel["active_calls"], list)
        self.assertIsInstance(bounded_tel["history"], list)
        self.assertIsInstance(bounded_tel["stats"], dict)

    def test_m9_telemetry_preserves_unicode_line_separators(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = telemetry_mod.TelemetryStore(path=Path(tmp) / "t.jsonl")
            cid = store.start_call(
                tool="codex_ask",
                model="m",
                reasoning_effort="low",
                sandbox="read-only",
                cwd=tmp,
                prompt="line1\u2028line2\u2029line3\x85end",
            )
            store.finish_call(cid, status="completed", summary_preview="sum\u2028ok\u2029done")
            snap = store.get_snapshot(limit=10)
            self.assertEqual(snap["stats"]["total_calls"], 1)
            self.assertEqual(snap["history"][0]["prompt_preview"], "line1\u2028line2\u2029line3\x85end")
            self.assertEqual(snap["history"][0]["summary_preview"], "sum\u2028ok\u2029done")

    def test_m10_git_delta_detects_committed_and_staged_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args: str) -> None:
                subprocess.run(["git", "-C", tmp, *args], check=True, capture_output=True)

            git("init")
            git("config", "core.autocrlf", "false")
            git("config", "commit.gpgsign", "false")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "CodexMCP Test")
            a = root / "a.txt"
            b = root / "b.txt"
            a.write_text("v1\n", encoding="utf-8")
            b.write_text("v1\n", encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "init")

            # 1) 任务期间产生提交并保持工作区干净
            before_commit = git_audit_mod.get_git_status_map(tmp)
            a.write_text("v2\n", encoding="utf-8")
            git("add", "a.txt")
            git("commit", "-m", "update a")
            delta_commit = git_audit_mod.compute_git_delta(tmp, before_commit)
            self.assertEqual(delta_commit["changed_files"], [{"path": "a.txt", "status": "committed(M)"}])
            self.assertIn("a.txt", delta_commit["diff_stat"])

            # 2) 任务期间仅暂存区变更（及已有暂存文件的二次索引修改）
            before_staged = git_audit_mod.get_git_status_map(tmp)
            b.write_text("v2-staged\n", encoding="utf-8")
            git("add", "b.txt")
            delta_staged = git_audit_mod.compute_git_delta(tmp, before_staged)
            self.assertEqual(delta_staged["changed_files"], [{"path": "b.txt", "status": "M"}])
            self.assertIn("b.txt", delta_staged["diff_stat"])

            # 保持工作区内容和 XY 状态码均为 MM，仅重新暂存新索引内容时也能通过索引 OID 检出
            b.write_text("v3-worktree\n", encoding="utf-8")
            before_reindex = git_audit_mod.get_git_status_map(tmp)
            git("add", "b.txt")
            b.write_text("v3-worktree\n", encoding="utf-8")
            delta_reindex = git_audit_mod.compute_git_delta(tmp, before_reindex)
            self.assertEqual([f["path"] for f in delta_reindex["changed_files"]], ["b.txt"])

        # 3) 空仓库连续产生多次提交后应覆盖全部提交文件并输出非空 diff_stat
        with tempfile.TemporaryDirectory() as empty_tmp:
            e_root = Path(empty_tmp)

            def egit(*args: str) -> None:
                subprocess.run(["git", "-C", empty_tmp, *args], check=True, capture_output=True)

            egit("init")
            egit("config", "core.autocrlf", "false")
            egit("config", "commit.gpgsign", "false")
            egit("config", "user.email", "test@example.com")
            egit("config", "user.name", "CodexMCP Test")
            before_init = git_audit_mod.get_git_status_map(empty_tmp)
            (e_root / "first.txt").write_text("hello\n", encoding="utf-8")
            egit("add", "first.txt")
            egit("commit", "-m", "first")
            (e_root / "second.txt").write_text("world\n", encoding="utf-8")
            egit("add", "second.txt")
            egit("commit", "-m", "second")
            delta_init = git_audit_mod.compute_git_delta(empty_tmp, before_init)
            self.assertEqual(
                delta_init["changed_files"],
                [
                    {"path": "first.txt", "status": "committed(A)"},
                    {"path": "second.txt", "status": "committed(A)"},
                ],
            )
            self.assertIn("first.txt", delta_init["diff_stat"])
            self.assertIn("second.txt", delta_init["diff_stat"])

    def test_m11_overlapping_parent_child_write_locks_serialize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "repo"
            child = parent / "pkg"
            child.mkdir(parents=True)
            client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
            self.addCleanup(client.shutdown)

            parent_entered = threading.Event()
            release_parent = threading.Event()
            child_entered = threading.Event()

            def _parent_worker() -> None:
                with client._cwd_write_lock(str(parent)):
                    parent_entered.set()
                    release_parent.wait(timeout=5.0)

            def _child_worker() -> None:
                with client._cwd_write_lock(str(child)):
                    child_entered.set()

            t1 = threading.Thread(target=_parent_worker, daemon=True)
            t2 = threading.Thread(target=_child_worker, daemon=True)
            t1.start()
            self.assertTrue(parent_entered.wait(timeout=3.0))
            t2.start()
            self.assertFalse(child_entered.wait(timeout=0.15))
            release_parent.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)
            self.assertTrue(child_entered.is_set())
            self.assertEqual(client._cwd_write_locks, {})

    def test_l2_codex_home_and_model_list_pagination_and_reasoning_effort_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom_home = Path(tmp) / "custom-codex"
            custom_home.mkdir()
            (custom_home / "config.toml").write_text(
                'model = "m-page-2"\nmodel_reasoning_effort = "xhigh"\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(custom_home)}):
                defaults = discovery_mod.read_codex_defaults()
                self.assertEqual(defaults["default_model"], "m-page-2")
                self.assertEqual(defaults["default_reasoning_effort"], "xhigh")

                client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
                self.addCleanup(client.shutdown)

                def fake_req(method: str, params: dict[str, Any], timeout_sec: float = 15.0) -> dict[str, Any]:
                    self.assertEqual(method, "model/list")
                    if not params.get("cursor"):
                        return {
                            "data": [
                                {
                                    "id": "m-page-1",
                                    "supportedReasoningEfforts": [
                                        {"reasoningEffort": "low"},
                                        {"reasoningEffort": "high"},
                                    ],
                                }
                            ],
                            "nextCursor": "c2",
                        }
                    return {
                        "data": [
                            {
                                "id": "m-page-2",
                                "supportedReasoningEfforts": [{"effort": "medium"}],
                            }
                        ],
                        "nextCursor": None,
                    }

                with (
                    mock.patch.object(client, "ensure_started"),
                    mock.patch.object(client, "_request", side_effect=fake_req),
                ):
                    listed = client.list_models()

            by_id = {m["id"]: m for m in listed["models"]}
            self.assertEqual(set(by_id), {"m-page-1", "m-page-2"})
            self.assertEqual(by_id["m-page-1"]["supported_reasoning_efforts"], ["low", "high"])
            self.assertEqual(by_id["m-page-2"]["supported_reasoning_efforts"], ["medium"])
            self.assertTrue(by_id["m-page-2"]["is_configured_default"])

    def test_l4_corrupt_or_empty_ui_bundle_fails_doctor_and_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ui_dir = Path(tmp) / "ui"
            ui_dir.mkdir()
            (ui_dir / "sidebar.html").write_bytes(b"\xff\xfe\x00invalid-utf8")
            (ui_dir / "dashboard.html").write_bytes(b"")
            with mock.patch.dict(os.environ, {"CODEX_MCP_UI_DIR": str(ui_dir)}):
                bundles = _platform.inspect_ui_bundles()
                self.assertFalse(bundles["sidebar"]["valid"])
                self.assertFalse(bundles["dashboard"]["valid"])
                with self.assertRaises(ValueError):
                    _platform.read_ui_bundle("sidebar")
                with self.assertRaises(ValueError):
                    _platform.read_ui_bundle("dashboard")

                client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=tmp)
                self.addCleanup(client.shutdown)
                with (
                    mock.patch.object(client, "ensure_started"),
                    mock.patch.object(
                        client,
                        "list_models",
                        return_value={
                            "user_agent": "codex/test",
                            "account": {"type": "chatgpt"},
                            "configured_default_model": "m",
                            "configured_default_reasoning_effort": "high",
                            "models": [{"id": "m"}],
                        },
                    ),
                ):
                    report = client.run_doctor()
                self.assertFalse(report["ok"])
                self.assertTrue(any("invalid UTF-8" in err for err in report.get("errors", [])))
                self.assertTrue(any("empty" in err for err in report.get("errors", [])))


if __name__ == "__main__":
    unittest.main()
