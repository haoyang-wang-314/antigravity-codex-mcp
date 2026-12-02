"""针对本地官方 Codex app-server 与 MCP App UI 的端到端 stdio 冒烟测试脚本。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"

# 与 server.py 对齐的 15 个对外注册工具顺序（9 个模型可见 + 6 个 app-only）
EXPECTED_TOOLS: list[str] = [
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
]


def send_rpc(
    proc: subprocess.Popen[bytes],
    req_id: int | None,
    method: str,
    params: dict[str, Any],
) -> dict[str, Any] | None:
    """向子进程发送单行 JSON-RPC 2.0 消息；若带 `id` 则同步读取一行响应。"""
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
    if req_id is not None:
        msg["id"] = req_id
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
    proc.stdin.flush()
    if req_id is None:
        return None
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError(f"MCP server closed before responding to {method}.")
    return json.loads(line.decode("utf-8"))


def parse_tool_payload(resp: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """拆解 `tools/call` 响应中的摘要首行、紧凑 JSON 正文与 `structuredContent`。"""
    if "error" in resp:
        raise RuntimeError(f"JSON-RPC error: {resp['error']}")
    result = resp["result"]
    if result.get("isError"):
        raise RuntimeError(f"Tool returned error: {result['content'][0]['text']}")
    text = result["content"][0]["text"]
    header, body = text.split("\n", 1)
    return header, json.loads(body), result.get("structuredContent") or {}


def main() -> None:
    """启动临时数据目录的 MCP 服务端进程，依次校验握手、UI 资源、只读问答与遥测记录。"""
    with tempfile.TemporaryDirectory(prefix="codex-smoke-data-") as tmp_dir:
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)

        proc = subprocess.Popen(
            [sys.executable, "-m", "codex_mcp", "--data-dir", tmp_dir],
            cwd=str(REPO_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            # 1. MCP 初始化握手与 capabilities 检查
            init_resp = send_rpc(proc, 1, "initialize", {"protocolVersion": "2025-03-26"})
            assert init_resp and init_resp["result"]["serverInfo"]["name"] == "codex-mcp"
            assert "resources" in init_resp["result"]["capabilities"]
            send_rpc(proc, None, "notifications/initialized", {})

            # 2. 校验工具列表顺序及前后端双 UI 资源与严格零外链 CSP
            list_resp = send_rpc(proc, 2, "tools/list", {})
            assert list_resp is not None
            tools = [t["name"] for t in list_resp["result"]["tools"]]
            assert tools == EXPECTED_TOOLS, f"Expected {EXPECTED_TOOLS}, got {tools}"
            print(f"tools/list OK ({len(tools)} tools):", tools)

            res_list = send_rpc(proc, 3, "resources/list", {})
            assert res_list is not None
            uris = [r["uri"] for r in res_list["result"]["resources"]]
            assert uris == ["ui://codex/sidebar.html", "ui://codex/dashboard.html"], uris

            for idx, uri in enumerate(uris, start=4):
                res_read = send_rpc(proc, idx, "resources/read", {"uri": uri})
                assert res_read is not None
                content = res_read["result"]["contents"][0]
                assert content["mimeType"] == "text/html;profile=mcp-app"
                assert '<script type="module">' in content["text"]
                assert content["_meta"]["ui"]["csp"] == {
                    "connectDomains": [],
                    "resourceDomains": [],
                    "frameDomains": [],
                }
                print(f"resources/read OK ({uri}): {len(content['text'])} chars")

            # 3. 查询可用模型并执行一次只读 codex_ask 校验模型与 Token 上报
            models_resp = send_rpc(proc, 6, "tools/call", {"name": "codex_list_models", "arguments": {}})
            assert models_resp is not None
            m_header, m_data, _ = parse_tool_payload(models_resp)
            print("codex_list_models HEADER:", m_header)
            models = m_data["models"]
            assert models, "Expected at least one available Codex model."
            target_model = (
                m_data.get("configured_default_model")
                or next((m["id"] for m in models if m.get("is_cli_default")), None)
                or models[0]["id"]
            )

            ask_resp = send_rpc(
                proc,
                7,
                "tools/call",
                {
                    "name": "codex_ask",
                    "arguments": {
                        "prompt": "Reply with exactly: OK",
                        "model": target_model,
                        "reasoning_effort": "low",
                    },
                },
            )
            assert ask_resp is not None
            a_header, a_data, a_structured = parse_tool_payload(ask_resp)
            print("codex_ask HEADER:", a_header)
            print("codex_ask TEXT:", a_data["text"])
            assert a_data["model"] == target_model
            assert a_structured["model"] == target_model
            assert a_data["reasoning_effort"] == "low"
            assert a_data.get("token_usage") and a_data["token_usage"]["total_tokens"] > 0
            print("codex_ask token_usage:", a_data["token_usage"])

            # 4. 验证遥测工具准确落盘了本次调用记录
            tel_resp = send_rpc(
                proc,
                8,
                "tools/call",
                {"name": "codex_get_telemetry", "arguments": {"limit": 10}},
            )
            assert tel_resp is not None
            t_header, t_data, _ = parse_tool_payload(tel_resp)
            print("codex_get_telemetry HEADER:", t_header)
            assert t_data["stats"]["total_calls"] == 1
            assert t_data["history"][0]["model"] == target_model
        finally:
            # 通过关闭 stdin 触发 EOF 优雅退出
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=10)
            stderr_out = proc.stderr.read().decode("utf-8", errors="replace").strip() if proc.stderr else ""
            if stderr_out:
                print("STDERR:", stderr_out)
            assert proc.returncode == 0, f"Unexpected exit code: {proc.returncode}"
    print("ALL LIVE SMOKE CHECKS PASSED")


if __name__ == "__main__":
    main()
