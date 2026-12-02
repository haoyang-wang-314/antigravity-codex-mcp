// 支持的中英文界面语言类型与本地持久化键名
export type Lang = "zh" | "en";

const STORAGE_KEY = "codex_mcp_ui_lang";

// 中英文双语 UI 文案词典
const MESSAGES = {
  zh: {
    monitorTitle: "Codex Monitor",
    officialBadge: "官方本地协议",
    officialBadgeTitle: "100% 调用本机 OpenAI 官方 codex app-server --stdio，无逆向、无第三方代理、无非官方封号风险",
    statusReady: "就绪",
    statusRunning: "{n} 运行中",
    autoOn: "自动刷新",
    autoOff: "已暂停",
    refresh: "刷新",
    refreshing: "刷新中…",
    updated: "已更新",
    refreshFailed: "刷新失败",
    clearHistory: "清空历史",
    clearConfirmBtn: "确认清空?",
    clearedToast: "已清空历史记录",
    tabOverview: "概览",
    tabTimeline: "调用历史",
    tabSystem: "系统与线程",
    liveTitle: "正在执行的 Codex 任务",
    orbWaiting: "等待 Codex 响应 ({time})",
    orbThinking: "深度推理中 ({time})",
    orbCoding: "正在修改源码 ({time})",
    orbExecuting: "运行终端命令 ({time})",
    orbCompleted: "已完成",
    orbFailed: "执行失败",
    orbIdle: "Codex 就绪",
    orbIdleSub: "等待下一次 Codex 任务派发",
    phaseIdle: "待命",
    phaseConnecting: "等待响应",
    phaseThinking: "深度思考",
    phaseCoding: "修改代码",
    phaseExecuting: "执行测试",
    phaseCompleted: "已完成",
    phaseFailed: "失败",
    copiedShort: "已复制",
    orbCallsFooter: "累计调用 {total} · 今日 {today}",
    orbDurationFooter: "平均耗时 {avg}",
    sidebarHeader: "任务进度",
    sidebarFilesLabel: "本次改动文件",
    quotaTitle: "Codex 官方额度",
    quota5h: "5 小时额度",
    quotaWeekly: "周额度 (7 天)",
    quotaRemaining: "剩余 {pct}%",
    quotaUsed: "已用 {pct}%",
    quotaResetIn: "{time}后重置",
    quotaResetAt: "{time} 重置",
    quotaCredits: "含 {n} 次免费重置券",
    quotaApiKey: "当前为官方 API Key 按量计费模式，无 5h / 周窗口额度限制。",
    quotaUnavailable: "暂未获取到官方额度信息",
    quotaRefresh: "刷新额度",
    quotaSource: "{plan} · 官方 RPC 实时同步",
    cancel: "中断",
    cancelling: "正在中断…",
    cancelledToast: "已发送中断指令",
    cancelFailed: "中断失败：{msg}",
    actionFailed: "操作失败：{msg}",
    kpiCalls: "调用次数（今日 / 累计）",
    kpiSuccess: "{rate}% 成功 · {failed} 失败",
    kpiNoCalls: "暂无调用",
    kpiTokens: "累计 Token",
    kpiCacheHit: "{rate}% 缓存命中",
    kpiLatency: "平均耗时",
    kpiP95: "P95 {p95}",
    kpiTopModel: "主力模型",
    kpiTopCalls: "{n} 次调用",
    chartTitle: "近 7 天趋势",
    chartCalls: "调用数",
    chartTokens: "Token 量",
    chartEmpty: "暂无近 7 天遥测数据",
    modelsShareTitle: "模型与推理等级分布",
    modelsCount: "{n} 个模型",
    noModelUsage: "暂无模型使用记录",
    healthTitle: "官方协议与环境健康",
    healthVerified: "官方直连 · 零风控",
    healthDegraded: "状态异常",
    healthChecking: "检测中…",
    healthProtocol: "通信协议",
    healthAuth: "认证模式",
    healthAuthChatgpt: "ChatGPT 官方订阅会话",
    healthAuthApiKey: "OpenAI 官方 API Key",
    healthProxy: "外部代理 / 中转",
    healthProxyNone: "无（本机官方二进制直连）",
    healthTelemetry: "遥测存储",
    healthTelemetryLocal: "仅本机 JSONL，零外传",
    healthBinary: "Codex 路径",
    healthPython: "Python / 服务版本",
    healthBundles: "UI 产物状态",
    healthRefresh: "重新检测",
    timelineTitle: "调用历史与检视",
    timelineCount: "共 {shown} / {total} 条",
    searchPlaceholder: "搜索 Prompt、模型、文件或 Thread ID",
    allModels: "全部模型",
    filterAll: "全部",
    filterTask: "编码任务",
    filterAsk: "只读问答",
    filterFailed: "失败",
    filterFiles: "有改文件",
    exportJson: "导出 JSON",
    exportedToast: "已导出历史 JSON",
    timelineEmpty: "没有匹配的调用记录。",
    copyPrompt: "复制 Prompt",
    copyThread: "复制 Thread ID",
    localModelsTitle: "本机可用 Codex 模型",
    loadingModels: "正在读取本机 Codex 模型…",
    noModels: "未检测到可用模型",
    configuredDefault: "当前默认",
    cliDefault: "CLI 默认",
    threadsTitle: "活跃 App-Server 线程",
    resetServer: "重置服务",
    resetConfirmBtn: "确认重置?",
    resetToast: "已重置 Codex app-server",
    noThreads: "当前没有活跃线程",
    closeThread: "关闭",
    closedThreadToast: "已关闭线程",
    turnsCount: "{n} 轮对话",
    tokensTotal: "总计",
    tokensInput: "输入",
    tokensCached: "缓存命中",
    tokensOutput: "输出",
    tokensReasoning: "推理输出",
    tokensUnavailable: "暂无 Token 统计",
    copied: "已复制 {label}",
    clipboardUnavailable: "剪贴板不可用，{label}：{value}",
    openedFileView: "已在侧栏打开文件",
    openFileTitle: "点击打开 {path}",
  },
  en: {
    monitorTitle: "Codex Monitor",
    officialBadge: "Official Local RPC",
    officialBadgeTitle: "100% official local OpenAI `codex app-server --stdio`. Zero reverse-engineering, zero third-party proxy, zero unofficial ban risk.",
    statusReady: "Ready",
    statusRunning: "{n} running",
    autoOn: "Auto",
    autoOff: "Paused",
    refresh: "Refresh",
    refreshing: "Refreshing…",
    updated: "Updated",
    refreshFailed: "Refresh failed",
    clearHistory: "Clear History",
    clearConfirmBtn: "Confirm Clear?",
    clearedToast: "Telemetry history cleared",
    tabOverview: "Overview",
    tabTimeline: "Timeline",
    tabSystem: "System & Threads",
    liveTitle: "Live In-Flight Codex Calls",
    orbWaiting: "Waiting for Codex ({time})",
    orbThinking: "Deep Reasoning ({time})",
    orbCoding: "Editing Files ({time})",
    orbExecuting: "Running Command ({time})",
    orbCompleted: "Completed",
    orbFailed: "Failed",
    orbIdle: "Codex Ready",
    orbIdleSub: "Standing by for the next Codex task",
    phaseIdle: "Idle",
    phaseConnecting: "Waiting",
    phaseThinking: "Thinking",
    phaseCoding: "Coding",
    phaseExecuting: "Running",
    phaseCompleted: "Done",
    phaseFailed: "Failed",
    copiedShort: "Copied",
    orbCallsFooter: "Total calls {total} · Today {today}",
    orbDurationFooter: "Avg {avg}",
    sidebarHeader: "Task Progress",
    sidebarFilesLabel: "Changed Files",
    quotaTitle: "Official Codex Quota",
    quota5h: "5-Hour Window",
    quotaWeekly: "Weekly Limit (7d)",
    quotaRemaining: "{pct}% left",
    quotaUsed: "{pct}% used",
    quotaResetIn: "Resets in {time}",
    quotaResetAt: "Resets {time}",
    quotaCredits: "{n} free reset credits",
    quotaApiKey: "Official API Key billing mode active — no 5h/weekly subscription window.",
    quotaUnavailable: "Quota information unavailable",
    quotaRefresh: "Refresh Quota",
    quotaSource: "{plan} · Live Official RPC",
    cancel: "Cancel",
    cancelling: "Cancelling…",
    cancelledToast: "Cancellation requested",
    cancelFailed: "Cancel failed: {msg}",
    actionFailed: "Action failed: {msg}",
    kpiCalls: "Calls (Today / Total)",
    kpiSuccess: "{rate}% success · {failed} failed",
    kpiNoCalls: "No calls yet",
    kpiTokens: "Total Tokens",
    kpiCacheHit: "{rate}% cache hit",
    kpiLatency: "Avg Latency",
    kpiP95: "P95 {p95}",
    kpiTopModel: "Primary Model",
    kpiTopCalls: "{n} calls",
    chartTitle: "7-Day Activity",
    chartCalls: "Calls",
    chartTokens: "Tokens",
    chartEmpty: "No 7-day telemetry available yet.",
    modelsShareTitle: "Model & Effort Share",
    modelsCount: "{n} models",
    noModelUsage: "No model usage recorded yet.",
    healthTitle: "Official Protocol Health",
    healthVerified: "Verified Official",
    healthDegraded: "Degraded",
    healthChecking: "Checking…",
    healthProtocol: "Protocol",
    healthAuth: "Auth Mode",
    healthAuthChatgpt: "ChatGPT Official Session",
    healthAuthApiKey: "Official OpenAI API Key",
    healthProxy: "External Proxy",
    healthProxyNone: "None (Direct Official Binary)",
    healthTelemetry: "Telemetry",
    healthTelemetryLocal: "Local JSONL only · Zero upload",
    healthBinary: "Codex Binary",
    healthPython: "Python / Server",
    healthBundles: "UI Bundles",
    healthRefresh: "Re-check",
    timelineTitle: "Call History",
    timelineCount: "{shown} / {total} calls",
    searchPlaceholder: "Search prompt, model, file, or thread ID",
    allModels: "All models",
    filterAll: "All",
    filterTask: "Tasks",
    filterAsk: "Ask",
    filterFailed: "Failed",
    filterFiles: "With Files",
    exportJson: "Export JSON",
    exportedToast: "History JSON exported",
    timelineEmpty: "No matching calls in history.",
    copyPrompt: "Copy Prompt",
    copyThread: "Copy Thread ID",
    localModelsTitle: "Local Codex Models",
    loadingModels: "Loading local Codex models…",
    noModels: "No local models detected",
    configuredDefault: "Configured default",
    cliDefault: "CLI default",
    threadsTitle: "Active App-Server Threads",
    resetServer: "Reset Server",
    resetConfirmBtn: "Confirm Reset?",
    resetToast: "Codex app-server reset",
    noThreads: "No active app-server threads",
    closeThread: "Close",
    closedThreadToast: "Thread closed",
    turnsCount: "{n} turns",
    tokensTotal: "Total",
    tokensInput: "Input",
    tokensCached: "Cached",
    tokensOutput: "Output",
    tokensReasoning: "Reasoning",
    tokensUnavailable: "Token usage unavailable",
    copied: "{label} copied",
    clipboardUnavailable: "Clipboard unavailable. {label}: {value}",
    openedFileView: "Opened in file view",
    openFileTitle: "Open {path}",
  },
} as const;

export type MessageKey = keyof typeof MESSAGES.en;

// 优先读取本地偏好，沙箱禁用存储时回退至浏览器语言环境
function detectInitialLang(): Lang {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved === "zh" || saved === "en") return saved;
  } catch {
    // 嵌入式 WebView 沙箱可能禁止访问 localStorage，忽略异常并回退
  }
  const nav = (typeof navigator !== "undefined" ? navigator.language : "en") || "en";
  return nav.toLowerCase().startsWith("zh") ? "zh" : "en";
}

let currentLang: Lang = detectInitialLang();
const listeners = new Set<(lang: Lang) => void>();

export function getLang(): Lang {
  return currentLang;
}

// 切换当前语言并通知所有已订阅组件重绘
export function setLang(lang: Lang): void {
  if (currentLang === lang) return;
  currentLang = lang;
  try {
    window.localStorage.setItem(STORAGE_KEY, lang);
  } catch {
    // 沙箱 iframe 下忽略持久化异常
  }
  document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  listeners.forEach((cb) => cb(lang));
}

export function toggleLang(): Lang {
  const next: Lang = currentLang === "zh" ? "en" : "zh";
  setLang(next);
  return next;
}

export function onLangChange(cb: (lang: Lang) => void): void {
  listeners.add(cb);
}

// 按当前语言解析文案模板并替换 `{key}` 占位符
export function t(key: MessageKey, params?: Record<string, string | number>): string {
  let text: string = MESSAGES[currentLang][key] ?? MESSAGES.en[key];
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      text = text.replaceAll(`{${k}}`, String(v));
    }
  }
  return text;
}
