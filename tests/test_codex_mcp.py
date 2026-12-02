"""CodexMCP 发现机制、配置解析、遥测统计、Git 增量审计与 MCP App 协议单元测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any
from unittest import mock

import codex_mcp
import codex_mcp.client as codex_mcp_client
import codex_mcp.discovery as codex_mcp_discovery
import codex_mcp.server as codex_mcp_server


class TestCodexDiscoveryAndConfig(unittest.TestCase):
    def test_find_codex_exe_prefers_explicit_and_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            suffix = ".exe" if sys.platform == "win32" else ""
            explicit = Path(tmp) / f"explicit{suffix}"
            env_exe = Path(tmp) / f"env{suffix}"
            explicit.write_text("", encoding="utf-8")
            env_exe.write_text("", encoding="utf-8")
            if sys.platform != "win32":
                os.chmod(explicit, 0o755)
                os.chmod(env_exe, 0o755)

            self.assertEqual(
                codex_mcp.find_codex_exe(str(explicit), appx_location_fn=lambda: None),
                os.path.normpath(str(explicit)),
            )
            with mock.patch.dict(os.environ, {"CODEX_BIN": str(env_exe)}):
                self.assertEqual(
                    codex_mcp.find_codex_exe(None, appx_location_fn=lambda: None),
                    os.path.normpath(str(env_exe)),
                )

    def test_find_codex_exe_prefers_config_windowsapps_over_glob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1120.6357.0_x64__abc"
            expected_exe = os.path.normpath(fake_root + r"\app\resources\codex.exe")

            cfg_file = Path(tmp) / "config.toml"
            cfg_file.write_text(
                f'notify = ["{fake_root.replace(chr(92), chr(92) * 2)}\\\\app\\\\tool.exe"]',
                encoding="utf-8",
            )

            with (
                mock.patch.dict(os.environ, {"CODEX_BIN": "", "SystemDrive": "C:"}),
                mock.patch.object(codex_mcp_discovery.sys, "platform", "win32"),
                mock.patch.object(codex_mcp_discovery, "_resolve_which_windows", return_value=None),
                mock.patch.object(
                    codex_mcp_discovery,
                    "_is_usable_executable",
                    side_effect=lambda p: os.path.normpath(p) == expected_exe,
                ),
            ):
                resolved = codex_mcp.find_codex_exe(
                    None,
                    config_path=cfg_file,
                    appx_location_fn=lambda: None,
                )
            self.assertEqual(resolved, expected_exe)

    def test_find_codex_exe_uses_platform_fallbacks(self) -> None:
        cases = (
            ("darwin", "/Applications/Codex.app/Contents/Resources/codex"),
            ("darwin", "/opt/homebrew/bin/codex"),
            ("linux", str(codex_mcp_discovery.safe_home() / ".local" / "bin" / "codex")),
            ("linux", "/usr/local/bin/codex"),
        )
        for platform, expected in cases:
            with (
                self.subTest(platform=platform, expected=expected),
                mock.patch.object(codex_mcp_discovery.sys, "platform", platform),
                mock.patch.dict(os.environ, {"CODEX_BIN": ""}),
                mock.patch.object(codex_mcp_discovery.shutil, "which", return_value=None),
                mock.patch.object(
                    codex_mcp_discovery,
                    "_is_usable_executable",
                    # 显式绑定循环变量 expected，避免延迟求值引发 B023 闭包捕获缺陷
                    side_effect=lambda path, exp=expected: os.path.normpath(path) == os.path.normpath(exp),
                ),
            ):
                appx_location_fn = mock.Mock()
                actual = codex_mcp.find_codex_exe(appx_location_fn=appx_location_fn)
                self.assertEqual(actual, os.path.normpath(expected))
                appx_location_fn.assert_not_called()

    def test_read_codex_defaults_parses_toml_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "config.toml").write_text(
                'model = "gpt-5.3-codex"\nmodel_reasoning_effort = "medium"\nservice_tier = "default"\n',
                encoding="utf-8",
            )
            (base / "models_cache.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "gpt-5.3-codex",
                                "display_name": "GPT-5.3-Codex",
                                "default_reasoning_level": "low",
                                "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}],
                                "visibility": "list",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            defaults = codex_mcp.read_codex_defaults(base)
            self.assertEqual(defaults["default_model"], "gpt-5.3-codex")
            self.assertEqual(defaults["default_reasoning_effort"], "medium")
            self.assertIn("gpt-5.3-codex", defaults["cached_models"])
            self.assertEqual(
                defaults["cached_models"]["gpt-5.3-codex"]["supported_reasoning_levels"],
                ["low", "high"],
            )

    def test_git_delta_reports_non_git_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(codex_mcp.get_git_status_map(tmp))
            delta = codex_mcp.compute_git_delta(tmp, None)
            self.assertEqual(delta, {"is_git_repo": False, "changed_files": [], "diff_stat": ""})

    def test_git_delta_detects_edits_to_already_dirty_files(self) -> None:
        """验证文件大小与 mtime 不变时仍能通过 SHA-1 指纹识别已脏文件的二次修改。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args: str) -> None:
                subprocess.run(["git", "-C", tmp, *args], check=True, capture_output=True)

            git("init")
            git("config", "core.autocrlf", "false")
            git("config", "commit.gpgsign", "false")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "CodexMCP Test")
            subdir = root / "workspace"
            subdir.mkdir()
            touched = subdir / "dirty file.txt"
            untouched = root / "previously-dirty.txt"
            for path in (touched, untouched):
                path.write_bytes(b"clean\n")
            git("add", ".")
            git("commit", "-m", "Initial commit")

            touched.write_bytes(b"dirty\n")
            untouched.write_bytes(b"user edits\n")
            sibling_untracked = root / "untracked.txt"
            sibling_untracked.write_bytes(b"first\n")
            sub_untracked = subdir / "sub-untracked.txt"
            sub_untracked.write_bytes(b"first\n")
            before = codex_mcp.get_git_status_map(str(subdir))
            self.assertEqual(codex_mcp.compute_git_delta(str(subdir), before)["diff_stat"], "")

            old_stat = touched.stat()
            touched.write_bytes(b"codex\n")
            os.utime(touched, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
            sibling_untracked.write_bytes(b"second\n")
            (root / "new.txt").write_bytes(b"new\n")
            sub_untracked.write_bytes(b"second\n")
            (subdir / "new-in-sub.txt").write_bytes(b"new\n")
            delta = codex_mcp.compute_git_delta(str(subdir), before)
            self.assertEqual(
                delta["changed_files"],
                [
                    {"path": "dirty file.txt", "status": "M"},
                    {"path": "new-in-sub.txt", "status": "??"},
                    {"path": "sub-untracked.txt", "status": "??"},
                ],
            )
            self.assertIn("dirty file.txt", delta["diff_stat"])
            self.assertNotIn("previously-dirty.txt", delta["diff_stat"])
            self.assertNotIn("new.txt", delta["diff_stat"])


class TestTelemetryStore(unittest.TestCase):
    def test_daily_trend_and_p95_use_all_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "telemetry.jsonl"
            store = codex_mcp.TelemetryStore(path=path)
            today = datetime.now().astimezone().date()
            days = [(today - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
            self.assertEqual(store.get_snapshot()["stats"]["p95_duration_ms"], 0)
            records = [
                {"date": days[-1], "duration_ms": i, "status": "completed", "token_usage": {"total_tokens": 2}}
                for i in range(1, 19)
            ]
            records.extend(
                [
                    {"date": days[-1], "duration_ms": 19, "status": "failed"},
                    {"date": (today - timedelta(days=7)).isoformat(), "duration_ms": 200, "status": "completed"},
                ]
            )
            path.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")

            snapshot = store.get_snapshot(limit=1)
            stats = snapshot["stats"]
            self.assertEqual(len(snapshot["history"]), 1)
            self.assertEqual(stats["p95_duration_ms"], 19)
            self.assertEqual([day["date"] for day in stats["daily_7d"]], days)
            self.assertEqual(
                stats["daily_7d"][0],
                {"date": days[0], "label": days[0][5:], "calls": 0, "tokens": 0, "failed": 0},
            )
            self.assertEqual(
                stats["daily_7d"][-1],
                {"date": days[-1], "label": days[-1][5:], "calls": 19, "tokens": 36, "failed": 1},
            )

    def test_record_active_complete_aggregate_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = codex_mcp.TelemetryStore(path=Path(tmp) / "telemetry.jsonl")
            cid = store.start_call(
                tool="codex_ask",
                model="test-model",
                reasoning_effort="low",
                sandbox="read-only",
                cwd=tmp,
                prompt="Explain X",
            )
            snap_live = store.get_snapshot(limit=10)
            self.assertEqual(len(snap_live["active_calls"]), 1)
            self.assertEqual(snap_live["active_calls"][0]["model"], "test-model")

            store.finish_call(
                cid,
                status="completed",
                model="test-model",
                reasoning_effort="low",
                sandbox="read-only",
                cwd=tmp,
                thread_id="th-1",
                duration_ms=1200,
                token_usage={
                    "input_tokens": 1000,
                    "cached_input_tokens": 400,
                    "output_tokens": 150,
                    "reasoning_output_tokens": 20,
                    "total_tokens": 1150,
                },
                summary_preview="Done",
            )

            snap = store.get_snapshot(limit=10)
            self.assertEqual(len(snap["active_calls"]), 0)
            self.assertEqual(snap["stats"]["total_calls"], 1)
            self.assertEqual(snap["stats"]["success_count"], 1)
            self.assertEqual(snap["stats"]["total_tokens"], 1150)
            self.assertEqual(snap["stats"]["cache_hit_rate"], 40.0)
            self.assertEqual(snap["stats"]["by_model"][0]["model"], "test-model")
            self.assertEqual(snap["history"][0]["thread_id"], "th-1")

            store.clear()
            snap_cleared = store.get_snapshot(limit=10)
            self.assertEqual(snap_cleared["stats"]["total_calls"], 0)
            self.assertEqual(snap_cleared["history"], [])


class TestAppServerClient(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.client = codex_mcp.CodexAppServerClient(sys.executable, data_dir=self.tmp)
        self.addCleanup(self.client.shutdown)

    def test_turn_notifications_update_live_steps_and_keep_final_message(self) -> None:
        """验证流式事件会更新实时步骤时间线（上限 12 条）并提取最终回复文本。"""
        snapshots: list[dict[str, Any]] = []

        def request(method: str, params: dict[str, Any], *, timeout_sec: float) -> dict[str, Any]:
            if method == "thread/start":
                return {"thread": {"id": "th-1"}, "sandbox": {"type": "readOnly"}, "cwd": str(Path(self.tmp).resolve())}
            self.assertEqual(method, "turn/start")
            events = self.client._thread_queues["th-1"]
            for kind in ("commandExecution", "fileChange", "reasoning", "mcpToolCall", "plan", "agentMessage"):
                item = {"type": kind, "phase": "final_answer", "text": "Final answer"}
                for state in ("started", "completed"):
                    events.put({"method": f"item/{state}", "params": {"turnId": "turn-1", "item": item}})
            events.put({"method": "turn/completed", "params": {"turn": {"id": "turn-1", "status": "completed"}}})
            return {"turn": {"id": "turn-1"}}

        telemetry = self.client.telemetry
        record_step = telemetry.record_step

        def on_step(call_id: str, kind: str, label: str) -> None:
            record_step(call_id, kind, label)
            snapshots.append(telemetry.get_snapshot()["active_calls"][0])

        with (
            mock.patch.object(self.client, "ensure_started"),
            mock.patch.object(self.client, "_request", side_effect=request),
            mock.patch.object(telemetry, "record_step", side_effect=on_step),
        ):
            result = self.client.ask(prompt="Test", cwd=self.tmp)

        self.assertEqual(result["text"], "Final answer")
        self.assertEqual(snapshots[0]["progress_note"], "Started command execution")
        self.assertEqual(len(snapshots[0]["steps"]), 1)
        self.assertEqual(len(snapshots[-1]["steps"]), 12)
        self.assertEqual(snapshots[-1]["steps"][-1]["label"], "Final answer")
        self.assertEqual(snapshots[-1]["steps"][-1]["kind"], "agentMessage")
        self.assertIn("ts", snapshots[-1]["steps"][-1])

    def test_step_history_is_bounded(self) -> None:
        store = self.client.telemetry
        call_id = store.start_call(
            tool="codex_ask",
            model=None,
            reasoning_effort=None,
            sandbox="read-only",
            cwd=self.tmp,
            prompt="Test",
        )
        for i in range(14):
            store.record_step(call_id, "reasoning", str(i))
        active = store.get_snapshot()["active_calls"][0]
        self.assertEqual([step["label"] for step in active["steps"]], list(map(str, range(2, 14))))
        self.assertEqual(active["progress_note"], "13")

    def test_followup_turns_serialize_and_close_and_reset_release_idle_locks(self) -> None:
        """验证同 thread 并发轮次串行执行，且 close/reset 后正确清理空闲锁。"""
        entered = threading.Event()
        release = threading.Event()
        waiting = threading.Event()
        second_entered = threading.Event()

        def execute(*, prompt: str, thread_id: str | None, **kwargs: Any) -> dict[str, Any]:
            if prompt == "first":
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("Test did not release the first turn")
            else:
                second_entered.set()
            return {"thread_id": thread_id}

        start_call = self.client.telemetry.start_call

        def track_call(**kwargs: Any) -> str:
            call_id = start_call(**kwargs)
            if kwargs["prompt"] == "second":
                waiting.set()
            return call_id

        with (
            mock.patch.object(self.client, "_execute_turn", side_effect=execute),
            mock.patch.object(self.client.telemetry, "start_call", side_effect=track_call),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            self.client._threads["th-1"] = {"thread_id": "th-1", "sandbox": "read-only", "cwd": self.tmp}
            first = pool.submit(self.client.ask, prompt="first", cwd=self.tmp, thread_id="th-1")
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(self.client.ask, prompt="second", cwd=self.tmp, thread_id="th-1")
                self.assertTrue(waiting.wait(5))
                self.assertFalse(second_entered.wait(0.1))
            finally:
                release.set()
            first.result(timeout=5)
            second.result(timeout=5)
        self.assertTrue(second_entered.is_set())
        self.assertTrue(self.client.manage_threads("close", "th-1")["closed"])
        self.assertEqual(self.client._thread_locks, {})
        self.client._threads["th-2"] = {"thread_id": "th-2"}
        with self.client._thread_turn_lock("th-2"):
            pass
        self.assertEqual(self.client.manage_threads("reset")["cleared_threads"], 1)
        self.assertEqual(self.client._thread_locks, {})

    def test_failed_start_reports_last_60_stderr_lines_and_clears_stale_threads(self) -> None:
        popen = subprocess.Popen
        script = "import sys\nfor i in range(80): print(f'diagnostic {i:02}', file=sys.stderr)"
        self.client._threads["stale"] = {"thread_id": "stale"}
        with mock.patch.object(
            codex_mcp_client.subprocess,
            "Popen",
            side_effect=lambda args, **kwargs: popen([sys.executable, "-c", script], **kwargs),
        ):
            with self.assertRaises(RuntimeError) as error:
                self.client.ensure_started()
        self.assertEqual(self.client.manage_threads("list")["count"], 0)
        lines = str(error.exception).splitlines()
        self.assertEqual(lines[-60:], [f"diagnostic {i:02}" for i in range(20, 80)])
        self.assertNotIn("diagnostic 19", lines)

    def test_doctor_reports_bundle_health_and_model_metadata(self) -> None:
        ui_dir = Path(self.tmp) / "ui_dist"
        ui_dir.mkdir(parents=True)
        (ui_dir / "sidebar.html").write_bytes(b"side")
        models = {
            "user_agent": "codex/test",
            "account": {"type": "chatgpt"},
            "configured_default_model": "test-model",
            "configured_default_reasoning_effort": "high",
            "models": [{"id": "test-model"}],
        }
        with (
            mock.patch.dict(os.environ, {"CODEX_MCP_UI_DIR": str(ui_dir)}),
            mock.patch.object(self.client, "ensure_started") as ensure_started,
            mock.patch.object(self.client, "list_models", return_value=models) as list_models,
        ):
            missing = self.client.run_doctor()
            self.assertFalse(missing["ok"])
            self.assertFalse(missing["ui_bundles"]["dashboard"]["exists"])
            (ui_dir / "dashboard.html").write_bytes(b"dashboard")
            report = self.client.run_doctor()

        self.assertEqual(ensure_started.call_count, 2)
        self.assertEqual(list_models.call_count, 2)
        self.assertTrue(report["ok"])
        self.assertEqual(report["server_version"], codex_mcp.__version__)
        self.assertEqual(report["python_version"], sys.version.split()[0])
        self.assertEqual(report["codex_exe"], os.path.normpath(sys.executable))
        self.assertEqual(report["account"], {"type": "chatgpt"})
        self.assertEqual(report["user_agent"], "codex/test")
        self.assertEqual(report["configured_default_model"], "test-model")
        self.assertEqual(report["configured_default_reasoning_effort"], "high")
        self.assertEqual(report["model_count"], 1)
        self.assertEqual(report["ui_bundles"]["sidebar"]["size_bytes"], 4)
        self.assertEqual(report["ui_bundles"]["dashboard"]["size_bytes"], 9)
        self.assertEqual(report["protocol"], "codex app-server --stdio")
        self.assertTrue(report["official_binary"])
        self.assertFalse(report["external_proxy"])
        self.assertEqual(report["auth_mode"], "chatgpt_official")

    def test_idle_timeout_extends_on_activity_and_reports_thread_id(self) -> None:
        """验证 Codex 持续吐出事件时自动续期空闲超时，静默卡死则按期报错。"""
        from codex_mcp.client import _resolve_timeout

        with mock.patch.dict(os.environ, {"CODEX_DEFAULT_TIMEOUT_SEC": "1200"}):
            self.assertEqual(_resolve_timeout(None, 600.0), 1200.0)
            self.assertEqual(_resolve_timeout(45.0, 600.0), 45.0)
        with mock.patch.dict(os.environ, {"CODEX_DEFAULT_TIMEOUT_SEC": ""}):
            self.assertEqual(_resolve_timeout(None, 600.0), 600.0)

        orig_max = max

        def _request(method: str, params: dict[str, Any], timeout_sec: float = 30.0) -> dict[str, Any]:
            if method == "turn/start":
                tid = params["threadId"]
                q = self.client._thread_queues[tid]

                def _emit() -> None:
                    time.sleep(0.08)
                    q.put({"method": "item/started", "params": {"turnId": "t1", "item": {"type": "reasoning"}}})
                    time.sleep(0.08)
                    q.put(
                        {
                            "method": "item/completed",
                            "params": {
                                "turnId": "t1",
                                "item": {"type": "agentMessage", "phase": "final_answer", "text": "done"},
                            },
                        }
                    )
                    q.put(
                        {
                            "method": "turn/completed",
                            "params": {"turnId": "t1", "turn": {"id": "t1", "status": "completed"}},
                        }
                    )

                threading.Thread(target=_emit, daemon=True).start()
                return {"turn": {"id": "t1"}}
            return {}

        with (
            mock.patch.object(self.client, "_request", side_effect=_request),
            mock.patch.object(
                codex_mcp_client,
                "max",
                create=True,
                side_effect=lambda a, b: b if a == 10.0 and b < 1.0 else orig_max(a, b),
            ),
        ):
            res = self.client._run_turn(
                "th-idle",
                {"model": "test-model", "reasoning_effort": "high", "sandbox": "readOnly"},
                "prompt",
                self.tmp,
                "read-only",
                "test-model",
                "high",
                0.12,
                time.monotonic(),
                None,
                None,
            )
            self.assertEqual(res["text"], "done")
            self.assertEqual(res["sandbox"], "read-only")

            with mock.patch.object(self.client, "_request", return_value={"turn": {"id": "t2"}}):
                with self.assertRaises(RuntimeError) as ctx:
                    self.client._run_turn(
                        "th-stuck",
                        {"model": "test-model", "reasoning_effort": "high", "sandbox": "readOnly"},
                        "prompt",
                        self.tmp,
                        "read-only",
                        "test-model",
                        "high",
                        0.08,
                        time.monotonic(),
                        None,
                        None,
                    )
            self.assertIn("th-stuck", str(ctx.exception))
            self.assertIn("without progress", str(ctx.exception))

    def test_quota_disk_cache_and_swr_instant_return(self) -> None:
        cache_path = Path(self.tmp) / "codex-mcp-quota-cache.json"
        cached = {
            "available": True,
            "mode": "chatgpt_official",
            "plan_type": "plus",
            "primary": {"used_percent": 10, "remaining_percent": 90, "window_minutes": 300, "resets_at": 1800000000},
            "secondary": {
                "used_percent": 40,
                "remaining_percent": 60,
                "window_minutes": 10080,
                "resets_at": 1800500000,
            },
            "reset_credits_available": 1,
            "fetched_at": int(time.time()) - 10,
        }
        cache_path.write_text(json.dumps(cached), encoding="utf-8")
        self.client._quota_cache_path = cache_path
        self.client._quota_cache = None
        self.client._load_quota_disk_cache()

        with mock.patch.object(self.client, "_fetch_rate_limits_live") as live_fetch:
            q = self.client.get_rate_limits(force=False)
            self.assertEqual(q["primary"]["remaining_percent"], 90)
            self.assertEqual(q["secondary"]["remaining_percent"], 60)
            live_fetch.assert_not_called()

        snap = self.client.get_telemetry(limit=5)
        self.assertEqual(snap["quota"]["primary"]["remaining_percent"], 90)

    def test_task_status_freezes_elapsed_ms_and_cancel_skips_finished_interrupt(self) -> None:
        """验证任务进入终态后冻结 elapsed_ms，且对已结束任务调用 cancel_task 不再下发 turn/interrupt。"""
        with self.client._state_lock:
            self.client._jobs["job-done"] = {
                "job_id": "job-done",
                "status": "completed",
                "cancel_requested": False,
                "cwd": self.tmp,
                "sandbox": "workspace-write",
                "model": "test-model",
                "reasoning_effort": "medium",
                "thread_id": "th-done",
                "turn_id": "turn-done",
                "started_at": 100.0,
                "finished_at": 102.5,
                "progress_note": "completed",
                "steps": [],
                "result": {"status": "completed"},
                "error": None,
            }

        with (
            mock.patch.object(codex_mcp_client.time, "monotonic", return_value=999.0),
            mock.patch.object(self.client, "_try_interrupt") as interrupt_mock,
        ):
            status_snap = self.client.task_status("job-done")
            self.assertEqual(status_snap["elapsed_ms"], 2500)
            cancelled_snap = self.client.cancel_task("job-done")
            self.assertEqual(cancelled_snap["status"], "completed")
            self.assertEqual(cancelled_snap["elapsed_ms"], 2500)
            interrupt_mock.assert_not_called()


class TestMcpFramingAndApps(unittest.TestCase):
    def test_initialize_tools_and_resources(self) -> None:
        dummy_client = mock.MagicMock()
        init_res = codex_mcp_server.handle_message(
            dummy_client,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        )
        self.assertEqual(init_res["protocolVersion"], "2025-03-26")
        self.assertEqual(init_res["serverInfo"]["version"], codex_mcp.__version__)
        self.assertEqual(init_res["capabilities"], {"tools": {}, "resources": {}})

        tools_res = codex_mcp_server.handle_message(
            dummy_client,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        by_name = {tool["name"]: tool for tool in tools_res["tools"]}
        self.assertEqual(
            list(by_name),
            [
                "codex_list_models",
                "codex_ask",
                "codex_run_task",
                "codex_start_task",
                "codex_task_status",
                "codex_cancel_task",
                "codex_manage_threads",
                "codex_open_monitor",
                "codex_open_status",
                "codex_get_telemetry",
                "codex_clear_telemetry",
                "codex_app_health",
                "codex_app_quota",
                "codex_app_models",
                "codex_app_threads",
            ],
        )
        self.assertTrue(by_name["codex_run_task"]["annotations"]["destructiveHint"])
        self.assertTrue(by_name["codex_start_task"]["annotations"]["destructiveHint"])
        self.assertTrue(by_name["codex_clear_telemetry"]["annotations"]["destructiveHint"])
        self.assertTrue(by_name["codex_cancel_task"]["annotations"]["destructiveHint"])
        self.assertFalse(by_name["codex_ask"]["annotations"]["destructiveHint"])

        self.assertNotIn("_meta", by_name["codex_ask"])
        self.assertNotIn("_meta", by_name["codex_run_task"])
        self.assertNotIn("_meta", by_name["codex_start_task"])
        self.assertNotIn("_meta", by_name["codex_task_status"])
        self.assertEqual(by_name["codex_open_monitor"]["_meta"]["ui"]["resourceUri"], codex_mcp_server.DASHBOARD_URI)
        self.assertEqual(
            [ep["type"] for ep in by_name["codex_open_monitor"]["_meta"]["com.google.antigravity/ui"]["entrypoints"]],
            ["global"],
        )
        self.assertEqual(by_name["codex_open_status"]["_meta"]["ui"]["resourceUri"], codex_mcp_server.SIDEBAR_URI)
        self.assertEqual(
            [ep["type"] for ep in by_name["codex_open_status"]["_meta"]["com.google.antigravity/ui"]["entrypoints"]],
            ["aux_pane"],
        )
        self.assertEqual(by_name["codex_get_telemetry"]["_meta"]["ui"]["visibility"], ["app"])
        self.assertEqual(by_name["codex_clear_telemetry"]["_meta"]["ui"]["visibility"], ["app"])
        self.assertEqual(by_name["codex_app_quota"]["_meta"]["ui"]["visibility"], ["app"])
        for app_name, public_name in (
            ("codex_app_models", "codex_list_models"),
            ("codex_app_threads", "codex_manage_threads"),
        ):
            self.assertEqual(by_name[app_name]["_meta"]["ui"]["visibility"], ["app"])
            self.assertEqual(by_name[app_name]["inputSchema"], by_name[public_name]["inputSchema"])

        res_list = codex_mcp_server.handle_message(
            dummy_client,
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
        )
        uris = [r["uri"] for r in res_list["resources"]]
        self.assertEqual(uris, [codex_mcp_server.SIDEBAR_URI, codex_mcp_server.DASHBOARD_URI])
        # 验证侧栏资源描述与 7 态粒子球实现保持一致
        sidebar_res = next(r for r in res_list["resources"] if r["uri"] == codex_mcp_server.SIDEBAR_URI)
        self.assertIn("7-state", sidebar_res["description"])
        for res in res_list["resources"]:
            self.assertEqual(
                res["_meta"]["ui"]["csp"],
                {"connectDomains": [], "resourceDomains": [], "frameDomains": []},
            )

    def test_app_tools_dispatch_and_format_output(self) -> None:
        client = mock.Mock()
        client.list_models.return_value = {"models": [], "configured_default_model": "test-model"}
        client.manage_threads.return_value = {"action": "close", "closed": True}
        client.run_doctor.return_value = {
            "ok": True,
            "protocol": "codex app-server --stdio",
            "auth_mode": "chatgpt_official",
        }
        client.get_rate_limits.return_value = {
            "available": True,
            "primary": {"remaining_percent": 95, "used_percent": 5, "window_minutes": 300},
            "secondary": {"remaining_percent": 66, "used_percent": 34, "window_minutes": 10080},
        }
        for name, arguments, data, header in (
            ("codex_app_models", {}, client.list_models.return_value, "[Codex Default Model: test-model"),
            (
                "codex_app_threads",
                {"action": "close", "thread_id": "th-1"},
                client.manage_threads.return_value,
                "[Codex Threads Action: close]",
            ),
            (
                "codex_app_health",
                {},
                client.run_doctor.return_value,
                "[Codex Health: OK | Protocol: codex app-server --stdio",
            ),
            (
                "codex_app_quota",
                {"force": True},
                client.get_rate_limits.return_value,
                "[Codex Quota | 5h Remaining: 95% | Weekly Remaining: 66%]",
            ),
        ):
            with self.subTest(name=name):
                result = codex_mcp_server.handle_message(
                    client,
                    {"method": "tools/call", "params": {"name": name, "arguments": arguments}},
                )
                self.assertEqual(result["structuredContent"], data)
                self.assertTrue(result["content"][0]["text"].startswith(header))
        client.list_models.assert_called_once_with()
        client.manage_threads.assert_called_once_with(action="close", thread_id="th-1")
        client.run_doctor.assert_called_once_with()
        client.get_rate_limits.assert_called_once_with(force=True)

    def test_app_quota_rejects_non_boolean_force(self) -> None:
        """验证 codex_app_quota 严格要求 force 为布尔类型，拒绝字符串或整数真值强转。"""
        client = mock.Mock()
        for bad_force in ("false", 1):
            with self.subTest(bad_force=bad_force):
                res = codex_mcp_server.handle_message(
                    client,
                    {
                        "jsonrpc": "2.0",
                        "id": 11,
                        "method": "tools/call",
                        "params": {"name": "codex_app_quota", "arguments": {"force": bad_force}},
                    },
                )
                self.assertTrue(res["isError"])
                self.assertIn("boolean", res["content"][0]["text"])
        client.get_rate_limits.assert_not_called()

    def test_doctor_cli_prints_json_and_returns_health_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for ok in (True, False):
                with (
                    self.subTest(ok=ok),
                    mock.patch.object(codex_mcp_server, "CodexAppServerClient") as client_class,
                    redirect_stdout(StringIO()) as output,
                ):
                    report = {"ok": ok, "model_count": int(ok)}
                    client_class.return_value.run_doctor.return_value = report
                    self.assertEqual(codex_mcp_server.main(["--doctor", "--data-dir", tmp]), 0 if ok else 1)
                    self.assertEqual(json.loads(output.getvalue()), report)
                    client_class.assert_called_once_with(data_dir=tmp)
                    client_class.return_value.run_doctor.assert_called_once_with()

    def test_resources_read_and_structured_content(self) -> None:
        dummy_client = mock.MagicMock()
        dummy_client.ask.return_value = {
            "status": "completed",
            "thread_id": "th-9",
            "model": "test-model",
            "reasoning_effort": "low",
            "sandbox": "read-only",
            "text": "OK",
        }

        call_res = codex_mcp_server.handle_message(
            dummy_client,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "codex_ask", "arguments": {"prompt": "hi"}},
            },
        )
        self.assertIn("structuredContent", call_res)
        self.assertEqual(call_res["structuredContent"]["model"], "test-model")
        self.assertIn("test-model", call_res["content"][0]["text"].splitlines()[0])

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sidebar.html").write_text(
                "<!doctype html><html><body>sidebar</body></html>", encoding="utf-8"
            )
            (Path(tmp) / "dashboard.html").write_text(
                "<!doctype html><html><body>dashboard</body></html>", encoding="utf-8"
            )
            with mock.patch.dict(os.environ, {"CODEX_MCP_UI_DIR": tmp}):
                for uri in (codex_mcp_server.SIDEBAR_URI, codex_mcp_server.DASHBOARD_URI):
                    read_res = codex_mcp_server.handle_message(
                        dummy_client,
                        {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": uri}},
                    )
                    item = read_res["contents"][0]
                    self.assertEqual(item["mimeType"], codex_mcp_server.MIME_MCP_APP)
                    self.assertIn("<!doctype html>", item["text"].lower())
                    self.assertEqual(
                        item["_meta"]["ui"]["csp"],
                        {"connectDomains": [], "resourceDomains": [], "frameDomains": []},
                    )


if __name__ == "__main__":
    unittest.main()
