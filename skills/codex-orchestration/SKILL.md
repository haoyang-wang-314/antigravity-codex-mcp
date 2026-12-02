---
name: codex-orchestration
description: >-
  Use this skill when delegating coding, refactoring, testing, or read-only
  second-opinion reviews from Google Antigravity to local OpenAI Codex via the
  codex MCP server, ensuring workspace boundaries, thread sandbox isolation,
  sequential execution, and model visibility.
---

# codex-orchestration: Antigravity 编排本地 Codex 执行规范 (v1.1.1)

本规范用于指导 Antigravity 的 Planner 与 Executor 安全、可控地把研发子任务委派给本机官方 OpenAI Codex（支持 Windows、macOS、Linux），并保证**工作区边界安全**、**只读/写入线程隔离**、**同工作区串行写入**与**模型透明可见**。

## 1. 先检查本机可用模型与环境健康

首次派发或不确定可用模型时，先调用 `codex_list_models` 获取本机最新可用模型列表与默认配置，再按任务复杂度选择 `model` 与 `reasoning_effort`：

- **常规编码 / 单测 / 中等重构**：优先使用 `configured_default_model` 对应的主力编码模型 + `medium`（简单清晰改动可用 `low`）。
- **复杂架构 / 疑难 Bug / 跨模块重构 / 深度评审**：显式选择列表中的强推理模型并提高 `reasoning_effort`（如 `high` / `xhigh`）。
- **严禁盲猜模型 ID**：必须使用 `codex_list_models` 返回列表中的 `id`（或省略以使用本机默认模型）。
- **连接异常诊断**：若提示找不到 Codex 可执行文件或认证失败，先引导用户运行环境自检：
  - 插件/源码目录：`PYTHONPATH=src uv run --no-project --python >=3.11 -m codex_mcp --doctor`
  - 已通过 `uv tool install` 安装：`codex-mcp --doctor`

## 2. 安全边界与线程隔离（硬性约束）

1. **工作区边界与 `CODEX_ALLOWED_ROOTS`**：
   - `codex_run_task` 与 `codex_start_task` 的 `cwd` **必须限定在当前活跃项目工作区内**；若配置了 `CODEX_ALLOWED_ROOTS`（路径分隔符分隔的白名单），服务端会直接拒绝白名单之外的 `cwd`。
   - 严禁向敏感目录（如 `~/.ssh`、`~/.gemini`、`~/.codex` 或系统目录）发起写入任务。
2. **用户审批门禁**：
   - `codex_run_task`、`codex_start_task` 与 `codex_clear_telemetry` 均标记为破坏性/写入操作且默认不自动放行，必须尊重 Antigravity 的工具审批确认流程，不得在未经用户授权的情况下绕过确认写入工作区。
3. **只读与写入线程隔离**：
   - `codex_ask` 强制运行于 `sandbox="read-only"`。
   - 服务端在 `thread/resume` 时会校验 `sandbox` 与规范化 `cwd`：向 `codex_ask` 传入由 `codex_run_task` 创建的 `workspace-write` `thread_id`，或跨不同 `cwd` 复用线程，都会被直接拒绝，从而杜绝只读咨询意外升级为写入权限。
   - 复盘或二审已有修改时，请为 `codex_ask` 开启新的只读线程，而不要复用写入线程。

## 3. Planner 规划契约

当 Planner 判断某步骤适合交给 Codex 时，应在执行计划中写明：
- **调用工具**：
  - `codex_ask`：常规只读分析、架构二审、根因诊断、代码评审（默认空闲超时 `600s`）。
  - `codex_run_task`：短耗时同步编码/测试任务（预计 2 分钟内完成；默认 `sandbox="workspace-write"`，空闲超时 `900s`）。
  - `codex_start_task`：**凡可能超过 2 分钟的任务（新项目脚手架、涉及 `uv sync`/依赖下载、跨多文件重构或 `high` 及以上深度推理）均优先使用异步任务**（可显式传 `sandbox="read-only"`，默认空闲超时 `1800s`），配合 `codex_task_status` 轮询、`codex_cancel_task` 中断，避免触碰 Antigravity MCP 客户端 3 分钟同步调用超时。
- **建议的 `model` 与 `reasoning_effort`**：长思考或冷启动建项任务优先用 `codex_start_task` + `codex_task_status` 异步轮询。
- **允许改动的目录/文件范围与禁止越界项**。
- **Codex 完成后本地验收命令**（如 `uv run ...` 单测、构建或 lint）。

## 4. 编写高质量 Task Brief（不要倾倒对话全文）

Codex 可直接读取 `cwd` 下的代码文件，`prompt` 应简洁结构化：
- **目标**：要实现或修复什么行为。
- **范围**：重点涉及的**项目源码与配置文件**路径，明确禁止修改的业务文件区域。
- **缓存与临时目录约束（重要）**：避免写成“禁止改动目录之外的任何文件”这类字面表述，以免 Codex 自行将 `UV_CACHE_DIR`、`TEMP`/`TMP` 重定向到项目内的 `.uv-cache`、`.tmp`；应明确要求 Codex **直接使用系统或 Codex 沙箱已授权的全局缓存与临时目录**，项目级工具缓存（`pytest`/`ruff`）统一隔离在 `.agents-runtime/<agent>/` 下（Codex 使用 `.agents-runtime/codex/`，Antigravity 使用 `.agents-runtime/antigravity/`），不要在项目根目录创建 `.uv-cache`、`.tmp` 等临时文件夹，也不要在测试中把临时目录硬编码在项目根目录下。
- **约束**：遵循项目代码规范、保持现有公共接口兼容。
- **验收**：需要满足的边界条件，以及交付前需自测的命令。

## 5. 串行工作区安全与多轮返工闭环

1. **串行写入原则**：在 `codex_run_task` 或 `codex_start_task` 对目标 `cwd` 执行 `workspace-write` 期间，Antigravity Executor **不得同时修改同一工作区文件**。
2. **异步状态监控**：使用 `codex_start_task` 获取 `job_id` 后，通过 `codex_task_status` 轮询直到 `completed`、`failed` 或 `cancelled`（调用 `codex_cancel_task` 后会先进入 `cancelling` 过渡态直至远端 turn 真正结束）；如需实时可视化，可调用 `codex_open_status`（右侧极简面板）或 `codex_open_monitor`（全局面板）。
3. **结果审计与本地验收**：
   - 检查返回的 `changed_files` 与 `diff_stat`，确认未越界修改。
   - 在本地运行计划指定的测试或构建命令验证结果。
4. **返工闭环（最多 2 轮）**：
   - 若本地测试/构建失败，将关键报错信息通过**同一个 `workspace-write` `thread_id`** 发回 `codex_run_task` 要求修复，无需重开会话。
   - 若连续 2 轮仍未通过，或需求超出原计划假设，停止重试并重新规划。

## 6. 强制模型可见性汇报格式

每次调用 Codex 完成后，工具输出首行会明确给出：
`[Codex Model: <model> | Reasoning: <reasoning_effort> | Sandbox: <sandbox> | Thread: <thread_id>]`

Executor 与最终回复给用户时，**必须明确标出本次实际使用的 Codex 模型与推理等级**，例如：
- `已委派本机 Codex（模型：<model>，推理等级：<reasoning_effort>，thread：<id>）完成修改：...`
- 若同一对话中多次调用了不同 Codex 模型，需分别列出各步骤对应的模型。
