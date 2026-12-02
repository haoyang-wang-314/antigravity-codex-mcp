# Antigravity Codex MCP (`codex-mcp` v1.1.1)

面向 **Google Antigravity** 的零运行时依赖本地 OpenAI Codex MCP 插件与 **Frosted Graphite** 实时监控面板（支持 Windows / macOS / Linux）。

## 核心架构与隐私安全

- **100% 官方协议直连**：直接拉起本机官方 `codex app-server --stdio`（标准本地 JSON-RPC），绝非逆向网页版、抓包 Cookie 或第三方代理中转。
- **零凭证接触**：不读取 `~/.codex/auth.json` 中的任何 Token 或 Cookie；登录态完全由官方 `codex` CLI / 桌面端维护。
- **零外部代理请求**：Python MCP 服务端（`dependencies = []`）自身不发起任何对外 HTTP 请求，所有模型通信均由本机官方 `codex` 进程直连 OpenAI 官方接口。
- **本地数据存储**：遥测日志（`codex-mcp-telemetry.jsonl`）与配额缓存（`codex-mcp-quota-cache.json`）仅存本机数据目录（插件模式使用 `${PLUGIN_DATA}`，独立模式默认 `~/.gemini/config/`）。

```text
Antigravity (Planner / Executor / UI Views)
   │  stdio MCP + SEP-1865 MCP Apps (dashboard.html / sidebar.html)
   ▼
codex-mcp (uv / Python >=3.11, 零外部依赖)
   │  codex app-server --stdio (本地 JSON-RPC)
   ▼
本机官方 OpenAI Codex CLI ──▶ OpenAI 官方服务
```

## 前置条件

1. 已安装 [`uv`](https://docs.astral.sh/uv/)（用于免配置拉起 Python `>=3.11` 运行时）。
2. 本机已安装并登录 **OpenAI 官方 Codex**（CLI 或桌面版均可，可在终端运行 `codex --version` / `codex login` 验证）。

## 安装方式

### 方式一：作为 Antigravity 原生插件安装（推荐）

本仓库根目录即为标准 Antigravity 插件结构（包含 `plugin.json`、`mcp_config.json`、`assets/logo.svg`、`rules/AGENTS.md` 与 `skills/codex-orchestration/SKILL.md`）。

- **Windows（PowerShell 7）**：将仓库目录复制或链接到 `%USERPROFILE%\.gemini\config\plugins\codex-mcp`
- **macOS / Linux**：将仓库目录复制或链接到 `~/.gemini/config/plugins/codex-mcp`
- 或在 `~/.gemini/config/plugins.json` 的 `entries` 中直接指向本仓库绝对路径。

插件启用后，Antigravity 会自动加载 MCP 服务（`uv run --quiet --no-progress --no-project --python >=3.11 -m codex_mcp --data-dir ${PLUGIN_DATA}`，零网络运行且跨平台通用）、常驻编排规则 `rules/AGENTS.md` 与 `codex-orchestration` Skill。

### 方式二：独立配置全局 `mcp_config.json`

如果不使用插件目录，可在 `~/.gemini/config/mcp_config.json` 中手动注册：

- **免安装直跑（零 PyPI 依赖）**：

```json
{
  "mcpServers": {
    "codex": {
      "command": "uv",
      "args": [
        "run",
        "--quiet",
        "--no-progress",
        "--no-project",
        "--python",
        ">=3.11",
        "-m",
        "codex_mcp"
      ],
      "env": {
        "PYTHONPATH": "/path/to/antigravity-codex-mcp/src",
        "PYTHONSAFEPATH": "1"
      }
    }
  }
}
```

- **或全局安装为 CLI 工具**：

```powershell
uv tool install /path/to/antigravity-codex-mcp
```

安装后在 `~/.gemini/config/mcp_config.json` 中直接设置 `"command": "codex-mcp"`（无需配置 `PYTHONPATH`）。

## 环境诊断（`--doctor`）

在仓库根目录执行以下命令，检查 `codex` 可执行文件探测、协议握手、认证模式与内置 UI 产物状态：

```powershell
# Windows (PowerShell 7)
$env:PYTHONPATH = "src"
uv run --no-project --python ">=3.11" -m codex_mcp --doctor
```

```bash
# macOS / Linux
PYTHONPATH=src uv run --no-project --python ">=3.11" -m codex_mcp --doctor
```

若已通过 `uv tool install` 安装，可直接执行：

```powershell
codex-mcp --doctor
```

## MCP 工具一览

| 工具名 | 类别 | 可见性 | 说明 |
| :--- | :--- | :--- | :--- |
| `codex_list_models` | 只读查询 | Model | 列出本机可用 Codex 模型、推理等级与默认配置 |
| `codex_ask` | 只读分析 | Model | 只读架构咨询、根因诊断与代码评审（强制 `read-only`） |
| `codex_run_task` | 同步写入 | Model | 在工作区 `cwd` 同步执行短耗时编码任务（建议 2 分钟内），返回 `changed_files` 与 `diff_stat` |
| `codex_start_task` | 异步任务 | Model | 后台启动长耗时任务（如脚手架、`uv sync`、大型重构，避免触碰客户端 3 分钟超时）并立即返回 `job_id` |
| `codex_task_status` | 状态查询 | Model | 查询异步任务进度、模型与最终结果 |
| `codex_cancel_task` | 任务控制 | Model + App | 中断运行中的异步任务 |
| `codex_manage_threads` | 会话管理 | Model | 列出活跃线程、关闭指定线程或重置 `app-server` |
| `codex_open_monitor` | 全局面板 | Model + Global | 打开完整 **Codex Monitor**（5h/周官方额度、KPI、7 天趋势、历史、线程管控） |
| `codex_open_status` | 侧栏面板 | Model + Aux Pane | 在右侧辅助面板打开极简 **Codex Status**（当前任务进度与 7 态粒子球） |
| `codex_get_telemetry` | 遥测拉取 | App-only | 供面板轮询在途调用、统计与历史（零主模型 Token） |
| `codex_clear_telemetry` | 遥测清理 | App-only | 清空本地持久化遥测记录 |
| `codex_app_health` | 健康检查 | App-only | 供面板展示协议状态、认证模式、二进制路径与 UI 产物状态 |
| `codex_app_quota` | 官方配额 | App-only | 通过 `account/rateLimits/read` 读取 5 小时与周配额（60s 缓存） |
| `codex_app_models` | 模型矩阵 | App-only | 供监控面板读取本机 Codex 模型列表 |
| `codex_app_threads` | 线程管控 | App-only | 供监控面板列出、关闭或重置线程 |

## 环境变量

| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CODEX_BIN` | 自动探测 | 显式指定官方 `codex` / `codex.exe` 可执行文件路径 |
| `CODEX_HOME` | `~/.codex` | 自定义本地 Codex 配置目录（读取 `config.toml` 默认模型与推理等级） |
| `CODEX_ALLOWED_ROOTS` | 未限制 | 允许作为任务 `cwd` 的根目录白名单（多路径以系统路径分隔符 `os.pathsep` 分隔） |
| `CODEX_MCP_DATA_DIR` | `~/.gemini/config` | 自定义本地数据目录（存放遥测与配额缓存；CLI 参数 `--data-dir` 优先级更高） |
| `CODEX_TELEMETRY_FILE` | `<data_dir>/codex-mcp-telemetry.jsonl` | 显式指定本地遥测 JSONL 文件路径 |
| `CODEX_ALLOW_API_KEY` | 未开启 | 设为 `1` / `true` 时保留 `OPENAI_API_KEY` / `CODEX_API_KEY` 走官方 API Key 计费 |
| `CODEX_MCP_UI_DIR` | 包内 `ui_dist/` | 开发调试时覆盖内置 UI HTML 产物目录 |
| `CODEX_DEFAULT_TIMEOUT_SEC` | `ask=600` / `run=900` / `start=1800` | 覆盖默认空闲超时秒数（收到进度事件时会自动续期） |

## 多 Agent 运行时缓存隔离（`.agents-runtime/`）

当 **Codex**（尤其是 Windows `elevated` 沙箱）与 **Antigravity** 在同一项目工作区交替运行 `pytest` / `ruff` 时，共用默认的 `.pytest_cache` / `.ruff_cache` 可能触发 Windows 跨沙箱 ACL 权限冲突（`[WinError 5]`）。推荐按 Agent 名称在工作区内隔离工具缓存：

```text
<project>/
└── .agents-runtime/
    ├── codex/        # pytest / ruff 缓存（仅 Codex 读写）
    └── antigravity/  # pytest / ruff 缓存（仅 Antigravity 读写）
```

- **服务端内置兜底**：`src/codex_mcp/git_audit.py` 默认忽略任意层级的 `.agents-runtime/` 目录，不会将其计入 `changed_files` 或 `diff_stat`。
- **全局 Git 忽略**（一次配置，对所有仓库生效，避免污染 `git status`）：
  在 `~/.gitignore_global` 写入 `.agents-runtime/`，并执行：
  ```powershell
  git config --global core.excludesFile ~/.gitignore_global
  ```
- **Codex 全局配置**（`~/.codex/config.toml`）：保持 `UV_CACHE_DIR` / `TEMP` / `TMP` 指向全局授权目录，将项目级测试与 lint 缓存隔离到 `.agents-runtime/codex/`：
  ```toml
  [shell_environment_policy.set]
  RUFF_CACHE_DIR = '.agents-runtime/codex/ruff'
  PYTEST_ADDOPTS = '-o cache_dir=.agents-runtime/codex/pytest'
  ```
- **Antigravity 全局规则**（`~/.gemini/GEMINI.md`）：约定直接运行 `pytest` / `ruff` 时路由到 `.agents-runtime/antigravity/`（例如 `pytest -o cache_dir=.agents-runtime/antigravity/pytest`、`ruff check --cache-dir .agents-runtime/antigravity/ruff`）。

## 安全加固摘要

- **默认不自动放行写操作**：插件 `mcp_config.json` 严格遵循 Antigravity Schema，启用 `PYTHONSAFEPATH=1` 隔离导入路径，不对 `codex_run_task`、`codex_start_task`、`codex_clear_telemetry` 预设自动批准；写任务工具均标记 `destructiveHint: true`。
- **只读 / 写入线程严格隔离与策略强校验**：`thread/start`、`thread/resume` 与 `turn/start` 统一校验实际生效的 `sandbox`、规范化 `cwd` 与 `approvalPolicy`（不匹配即拒绝并退订），`codex_ask` 无法复用 `workspace-write` 线程；重叠父子路径写任务采用串行锁保护。
- **工作区边界与子进程环境裁剪**：支持 `CODEX_ALLOWED_ROOTS` 白名单校验与目录标识 `(st_dev, st_ino)` 复验；拉起 `codex app-server` 时默认剥离 `OPENAI_API_KEY`、`CODEX_API_KEY`、常见宿主机凭据环境变量（`AWS_*`、`GITHUB_TOKEN`、`GH_TOKEN`、`*_SECRET`、`*_TOKEN` 等）以及 MCP 自身包装变量（`UV_RUN_RECURSION_DEPTH`、`VIRTUAL_ENV`、`PYTHONSAFEPATH` 与插件自身 `PYTHONPATH`），同时完整保留 `UV_CACHE_DIR`/`TEMP`/`TMP`。
- **Git 审计隔离与本地存储/UI 加固**：只读任务跳过宿主机 Git 调用，写任务 Git 审计禁用 `fsmonitor`/`diff.external`/`hooksPath` 并中和自定义 `filter.*`；遥测日志对常见凭据片段脱敏，采用跨平台文件锁与原子写入（POSIX `0600`）；面板工具 `structuredContent` 同步脱敏并限流；UI 单文件产物内置严格 CSP，并拦截 UNC 路径与相对路径越界跳转。

## 更新日志

- **v1.1.1（2026-12-03）**：完成全面代码安全审计加固与结构精简——新增 `PYTHONSAFEPATH=1` 导入隔离、统一 `sandbox`/`cwd`/`approvalPolicy` 策略强校验与目录标识复验、只读跳过 Git 与 `filter.*` 中和、重叠路径写锁、不可逆异步取消状态机、面板 `structuredContent` 脱敏限流、Windows Job Object / POSIX 非阻塞文件锁及前端/后端冗余清理。
- **v1.1.0（2026-12-02）**：修复 **Codex Status** 与 **Codex Monitor** 面板在窄视口及超长文本/模型名下，文字与 `.dot-progress` 进度条整体冲出卡片右边界的问题，补齐省略截断与 `title` 悬浮提示并重新打包内置 UI。
- **v1.0.0（2026-12-02）**：首个跨平台 Antigravity 原生插件基线版本，包含零依赖官方 `codex app-server --stdio` 桥接、双 Frosted Graphite MCP App 监控面板、线程与工作区安全隔离、`.agents-runtime/` 缓存审计忽略以及 Pyright 严格类型标注。

完整变更记录请参阅 [CHANGELOG.md](./CHANGELOG.md)。

## 开发测试与 UI 构建

```powershell
# 运行 Python 单元测试（零依赖）
$env:PYTHONPATH = "src"
uv run --no-project --python 3.11 -m unittest discover -s tests -v

# 若已安装 dev 依赖，也可运行 pytest / ruff
uv run pytest
uv run ruff check src tests

# 修改 ui/src/ 后重新打包单文件 UI（输出至 src/codex_mcp/ui_dist/）
cd ui && npm install && npm run build
```

## 开源许可、致谢与贡献者

本项目基于 [poliucode/antigravity-codex-mcp](https://github.com/poliucode/antigravity-codex-mcp) 进行二次开发与持续演进，遵循 **MIT License**（完整版权与许可条款详见 [LICENSE](./LICENSE)）。

- **上游原作者**：[@poliucode](https://github.com/poliucode)
- **Fork 维护者 / 贡献者**：[@haoyang-wang-314](https://github.com/haoyang-wang-314)
- **AI 协作贡献者**：**Google Antigravity**（辅助跨平台插件现代化改造、安全加固、UI 卡片溢出修复、端到端测试验收与文档维护）、**OpenAI Codex**（独立只读安全审计、修复复核与代码精简重构）
