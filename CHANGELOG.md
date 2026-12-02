# 更新日志 (Changelog)

本项目所有重要变更均记录于此文件。

## [1.1.1] - 2026-12-03

### 安全加固
- **Python 导入路径隔离**：在 `mcp_config.json` 中启用 `PYTHONSAFEPATH=1` 阻止当前目录劫持标准库/包导入，并在拉起 `codex app-server` 子进程时剥离外层 `PYTHONSAFEPATH`，避免影响目标项目工作区内的 Python 工具链。
- **策略与工作目录强校验**：统一 `thread/start`、`thread/resume` 与 `turn/start` 的实际生效策略校验（显式下发 `sandboxPolicy`、`cwd`、`approvalPolicy`，校验失败立即 `thread/unsubscribe`），拒绝非法/空 `CODEX_ALLOWED_ROOTS` 条目，并在运行前以目录标识 `(st_dev, st_ino)` 复验防 TOCTOU 路径替换。
- **Git 变更审计隔离与 fail-closed 防护**：只读任务跳过宿主机 Git 调用（返回 `git_audit_skipped: true`）；写任务 Git 审计强制 `--no-optional-locks`、禁用 `fsmonitor` / `diff.external` / `hooksPath`，并通过严格 UTF-8 `git config -z` 检测并中和自定义 `filter.*` 驱动（解析异常时 fail-closed 降级）。
- **面板结构化载荷脱敏与大小上限**：`codex_open_monitor` 与 `codex_open_status` 对 `content` 与 `structuredContent` 同步使用脱敏摘要，并对响应 `structuredContent` 施加字节上限与可渲染最小遥测骨架兜底；前端 `ontoolresult` / `fetchTelemetry` 增加 `TelemetrySnapshot` 类型守卫。

### 修复
- **异步取消与并发写锁稳定性**：为后台任务引入不可逆 `cancel_event` 与 `cancelling` 状态，修复取消窗口竞态；采用基于 `threading.Condition` 的重叠路径感知写锁，阻止父/子目录并发写入冲突。
- **流式保活与生命周期收敛**：流式增量事件自动续期空闲超时；统一中断路径与单调完成水位保护未收敛 turn；区分永久 `shutdown()` 与可恢复 `reset()`，关闭 stdin 管道并接入 Windows Job Object，在 EOF 时及时取消排队任务。
- **Git 审计、遥测与配额精度提升**：Git 审计限定于 `cwd`（`-- .`）、使用 `-z` 二进制路径解析并对比 `HEAD`/暂存区/工作树快照（覆盖空仓库与已提交改动）；修复遥测按物理 `\n` 切分、Python 3.14 `stat()` 兼容及清理失败上报；支持 `CODEX_HOME` 与模型分页 `nextCursor`；前端配额采纳按 `fetched_at` 与请求序号防旧值覆盖。
- **POSIX 文件锁与 UI 产物完整性检查**：POSIX 文件锁改为非阻塞轮询以支持真实超时；统一校验 `ui_dist/*.html` 非空且为合法 UTF-8。

### 重构与精简
- 合并 `ui/src/particle-orb.ts` 几何渲染与过渡辅助逻辑，统一 `ui/src/shared.ts` / `ui/src/dashboard.ts` / `ui/src/sidebar.ts` 的进度格式化、状态样式映射与本地存储偏好读写。
- 精简 `src/codex_mcp/git_audit.py`、`src/codex_mcp/client.py` 与 `src/codex_mcp/server.py` 中的重复 Git 命令封装、校验路径与载荷裁剪分支，提升可维护性并重新构建 `ui_dist/` 产物。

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
