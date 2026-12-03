# 更新日志 (Changelog)

本项目所有重要变更均记录于此文件。

## [1.1.1] - 2026-12-03

### 变更
- **多 Agent 独立运行时缓存隔离（`.*_runtime/`）**：取消共用父目录 `.agents-runtime/`，改用各 Agent 独立的顶层隐藏目录（如 `.codex_runtime/`、`.agy_runtime/`），彻底规避 Windows 跨沙箱共用父目录可能触发的 ACL 权限冲突。`src/codex_mcp/git_audit.py` 改为正则匹配 `^\.[A-Za-z0-9][A-Za-z0-9_-]*_runtime$`（不会误伤普通非点目录或空名 `._runtime/`），同步更新 `.gitignore`、插件规则、Skill 与说明文档。

### 修复与加固
- **Windows 子进程与并发死锁修复**：为 `git_audit` 与 `discovery` 子进程显式传入 `stdin=DEVNULL` 避免 Windows stdio 互锁；完善完整进程树终止、避免 `stdout.close()` 阻塞，优化 `stdin` EOF 时的客户端与线程池关闭顺序，补齐按工作目录维度的 `workspace-write` 串行锁与严格类型约束（`PopenKwargs` TypedDict）。
- **UI 交互加固与计时格式优化**：用内联两步确认替代受沙箱拦截的 `window.confirm`，在单任务 Overview Hero 卡片补充直接取消任务操作，校验工具调用 `isError` 并回传刷新错误，修复 400px 窄屏图表提示溢出，并将所有耗时与计时统一格式化为整数。

## [1.1.0] - 2026-12-02

### 修复
- **UI 卡片右边界溢出修复**：修复 **Codex Status** 右侧极简面板（`sidebar.html`）与 **Codex Monitor** 全局面板（`dashboard.html`）在窄视口或超长无空格文本、文件路径、模型标识下，文字与 `.dot-progress` 进度条整体冲出卡片右边界的问题。
- **网格与容器宽度约束**：为 `ui/src/dashboard.ts`、`ui/src/sidebar.ts` 与 `ui/src/shared.ts` 中的核心容器统一补充 `grid-template-columns: minmax(0, 1fr)`、`min-width: 0`、`width: 100%`、`max-width: 100%` 与 `overflow: hidden`（覆盖 `.sb-card`、`.orb-hero`、`.dash`、`.section`、`.kpi-card`、`.step-list`、`.orb-step-list`、`.dot-progress`、`.sb-foot`、`.md-body` 等），消除横向溢出。
- **窄屏文本省略与悬停提示**：为 `.sb-meta`、`.sb-prompt`、`.orb-pct`、`.orb-sub` 及 `.step-pill > span` 补齐单行省略截断（`text-overflow: ellipsis`），并为进度摘要和模型百分比补充 `title` 悬浮完整展示。
- **内置 UI 产物更新**：重新构建单文件产物 `src/codex_mcp/ui_dist/sidebar.html` 与 `src/codex_mcp/ui_dist/dashboard.html`，通过 300px–960px 多视口无头浏览器 DOM 边界校验。

## [1.0.0] - 2026-12-02

### 新增
- **跨平台 Antigravity 原生插件架构**：提供标准插件结构（`plugin.json`、`mcp_config.json`、`assets/logo.svg`、`rules/AGENTS.md`、`skills/codex-orchestration/SKILL.md`）与零外部运行时依赖的 Python MCP 服务端（`src/codex_mcp`，支持 Windows / macOS / Linux），直连本机官方 `codex app-server --stdio`。
- **完整 MCP 工具与实时监控面板**：
  - 模型与编排工具：`codex_list_models`、`codex_ask`、`codex_run_task`、`codex_start_task`、`codex_task_status`、`codex_cancel_task`、`codex_manage_threads`。
  - SEP-1865 MCP Apps 双内嵌监控面板：`codex_open_status`（右侧极简执行状态与粒子球）与 `codex_open_monitor`（5 小时/周官方配额、Token 遥测、7 天趋势、历史与线程管控）。
  - 环境自检命令：`codex-mcp --doctor`（或 `uv run --no-project --python >=3.11 -m codex_mcp --doctor`）。
- **多 Agent 缓存隔离（`.agents-runtime/`）**：`src/codex_mcp/git_audit.py` 默认忽略任意层级的 `.agents-runtime/` 目录，避免 Codex 与 Antigravity 在同一工作区运行 `pytest` / `ruff` 时触发跨沙箱缓存权限冲突或污染变更审计结果。

### 安全加固与工程规范
- **写操作审批门禁与线程隔离**：默认不自动放行写任务与遥测清理（标记 `destructiveHint: true`）；`thread/resume` 严格校验 `sandbox` 与规范化 `cwd`，禁止只读咨询复用写入线程或跨目录复用线程。
- **工作区边界与子进程环境裁剪**：支持 `CODEX_ALLOWED_ROOTS` 白名单限制；拉起 `codex app-server` 时剥离宿主机凭据与外层虚拟环境包装变量；遥测日志支持敏感凭据脱敏与跨平台原子写锁；内嵌 UI 启用严格无外链 CSP。
- **严格静态类型与文档完善**：`pyproject.toml` 启用 Pyright `strict` 模式，全量补齐 `src/codex_mcp/` 严格类型标注、中文模块/函数文档注释与单元测试套件。
