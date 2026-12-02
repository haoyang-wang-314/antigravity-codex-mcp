import {
  applyDocumentTheme,
  applyHostStyleVariables,
  type App,
  type McpUiHostContext,
} from "@modelcontextprotocol/ext-apps";
import { unknown as unknownResult } from "zod/v4-mini";
import { getLang, t } from "./i18n.js";
import { ICONS } from "./icons.js";

export const CODEX_MARK_SVG = ICONS.codexMark;
export const SHIELD_SVG = ICONS.shield;

export interface TokenUsage {
  input_tokens: number;
  cached_input_tokens: number;
  output_tokens: number;
  reasoning_output_tokens: number;
  total_tokens: number;
}

export interface ChangedFile {
  path: string;
  status: string;
}

export interface CallStep {
  ts: string;
  kind: string;
  label: string;
}

export interface TelemetryDay {
  date: string;
  label: string;
  calls: number;
  tokens: number;
  failed: number;
}

export interface CodexCallPayload {
  tool?: string;
  status?: string;
  job_id?: string;
  thread_id?: string;
  turn_id?: string;
  model?: string;
  reasoning_effort?: string;
  sandbox?: string;
  cwd?: string;
  duration_ms?: number;
  elapsed_ms?: number;
  token_usage?: TokenUsage | null;
  text?: string;
  summary_preview?: string;
  prompt_preview?: string;
  progress_note?: string;
  steps?: CallStep[];
  changed_files?: ChangedFile[];
  diff_stat?: string;
  error?: string;
  result?: CodexCallPayload | null;
}

export interface TelemetryModelBucket {
  model: string;
  calls: number;
  completed: number;
  failed: number;
  total_tokens: number;
  total_duration_ms: number;
  avg_duration_ms: number;
  efforts: Record<string, number>;
}

export interface TelemetryRecord {
  call_id: string;
  job_id?: string | null;
  timestamp: string;
  date: string;
  tool: string;
  status: string;
  model: string;
  reasoning_effort: string;
  sandbox: string;
  cwd: string;
  thread_id?: string | null;
  duration_ms: number;
  elapsed_ms?: number;
  token_usage?: TokenUsage | null;
  prompt_preview: string;
  summary_preview: string;
  progress_note?: string;
  steps?: CallStep[];
  changed_files?: ChangedFile[];
  diff_stat?: string;
  error?: string | null;
}

export interface TelemetrySnapshot {
  active_calls: TelemetryRecord[];
  stats: {
    today_calls: number;
    total_calls: number;
    success_count: number;
    failed_count: number;
    avg_duration_ms: number;
    p95_duration_ms?: number;
    daily_7d?: TelemetryDay[];
    total_tokens: number;
    input_tokens: number;
    cached_input_tokens: number;
    output_tokens: number;
    reasoning_output_tokens: number;
    cache_hit_rate: number;
    by_model: TelemetryModelBucket[];
  };
  history: TelemetryRecord[];
  quota?: QuotaPayload | null;
  defaults: {
    default_model?: string | null;
    default_reasoning_effort?: string | null;
    codex_exe?: string | null;
  };
}

export interface ModelListPayload {
  configured_default_model?: string | null;
  models: {
    id: string;
    display_name: string;
    description: string;
    default_reasoning_effort?: string | null;
    supported_reasoning_efforts: string[];
    is_cli_default: boolean;
    is_configured_default: boolean;
  }[];
}

export interface ThreadListPayload {
  action: "list";
  count: number;
  threads: {
    thread_id: string;
    model?: string | null;
    reasoning_effort?: string | null;
    cwd: string;
    turn_count: number;
  }[];
}

export interface QuotaWindow {
  used_percent: number;
  remaining_percent: number;
  window_minutes: number;
  resets_at?: number | null;
}

export interface QuotaPayload {
  available: boolean;
  mode: "chatgpt_official" | "api_key" | "unavailable";
  ordinary_usage_allowed?: boolean;
  plan_type?: string | null;
  primary?: QuotaWindow | null;
  secondary?: QuotaWindow | null;
  reset_credits_available?: number;
  fetched_at?: number;
  reason?: string;
}

export interface HealthPayload {
  ok: boolean;
  server_version?: string;
  python_version?: string;
  protocol?: string;
  official_binary?: boolean;
  external_proxy?: boolean;
  telemetry_storage?: string;
  auth_mode?: string;
  codex_exe?: string | null;
  user_agent?: string | null;
  account?: { type?: string | null; plan_type?: string | null };
  configured_default_model?: string | null;
  configured_default_reasoning_effort?: string | null;
  model_count?: number;
  ui_bundles?: Record<string, { path: string; exists: boolean; size_bytes: number }>;
  errors?: string[];
}

export function escapeHtml(value: unknown): string {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function toFiniteNumber(value: unknown): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

// 统一将毫秒耗时格式化为无小数的整数文本（<1s 显示整数 ms，>=1s 显示整数 s 或 m s）
export function formatDuration(ms?: number | null): string {
  const val = toFiniteNumber(ms);
  if (val === null || val < 0) return "—";
  if (val < 1000) return `${Math.round(val)}ms`;
  const totalSec = Math.round(val / 1000);
  if (totalSec < 60) return `${totalSec}s`;
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}m ${s}s`;
}

// 实时运行计时器专用：始终以纯整数秒（0s / 43s / 1m 58s）递增显示，避免小数跳动
export function formatElapsed(ms?: number | null): string {
  const val = toFiniteNumber(ms);
  if (val === null || val < 0) return "0s";
  const totalSec = Math.floor(val / 1000);
  if (totalSec < 60) return `${totalSec}s`;
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}m ${s}s`;
}

export function formatTokens(n?: number | null): string {
  const val = toFiniteNumber(n);
  if (val === null) return "0";
  if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 10_000) return `${(val / 1000).toFixed(1)}K`;
  return val.toLocaleString();
}

export function shortCwd(cwd?: string | null): string {
  if (!cwd) return "";
  const parts = cwd.replaceAll("\\", "/").split("/").filter(Boolean);
  if (parts.length <= 2) return cwd;
  return `…/${parts.slice(-2).join("/")}`;
}

export function formatClockTime(timestamp: string): string {
  return timestamp.match(/T(\d\d:\d\d:\d\d)/)?.[1] || timestamp;
}

// 将宿主下发的主题名与 CSS 变量同步到当前文档根节点
export function applyThemeFromContext(ctx: McpUiHostContext | undefined): void {
  if (!ctx) return;
  if (ctx.theme) {
    applyDocumentTheme(ctx.theme);
    document.documentElement.dataset.theme = ctx.theme;
  }
  if (ctx.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
  requestAnimationFrame(() => {
    document.documentElement.dataset.ready = "1";
  });
}

export function bindThemeLifecycle(app: App): void {
  app.onhostcontextchanged = (ctx) => applyThemeFromContext(ctx);
}

// 从 MCP ToolResult 中提取文本错误信息
export function extractToolError(toolResult: unknown): string {
  if (!toolResult || typeof toolResult !== "object") return "Tool call failed";
  const content = (toolResult as { content?: unknown }).content;
  if (Array.isArray(content)) {
    const texts = content
      .filter((item): item is { type: string; text: string } => {
        return Boolean(item && typeof item === "object" && (item as { type?: unknown }).type === "text" && typeof (item as { text?: unknown }).text === "string");
      })
      .map((item) => item.text.trim())
      .filter(Boolean);
    if (texts.length) return texts.join(" ");
  }
  return "Tool call failed";
}

// 统一调用服务端 MCP 工具并检查协议级 isError 标志，失败时抛出携带文本的 Error
export async function callToolOrThrow(
  app: App,
  name: string,
  args: Record<string, unknown> = {},
): Promise<ReturnType<App["callServerTool"]> extends Promise<infer R> ? R : never> {
  const res = await app.callServerTool({ name, arguments: args });
  if (res && typeof res === "object" && "isError" in res && res.isError) {
    throw new Error(extractToolError(res));
  }
  return res;
}

// 优先提取 structuredContent；若宿主仅返回文本 JSON 则回退解析首个 JSON 对象
export function extractStructuredPayload<T = Record<string, any>>(toolResult: any): T | null {
  if (!toolResult) return null;
  if (toolResult.structuredContent && typeof toolResult.structuredContent === "object") {
    return toolResult.structuredContent as T;
  }
  const textBlock = Array.isArray(toolResult.content)
    ? toolResult.content.find((item: any) => item?.type === "text" && typeof item.text === "string")
    : null;
  if (!textBlock) return null;
  const raw: string = textBlock.text;
  const braceIdx = raw.indexOf("{");
  if (braceIdx === -1) return null;
  try {
    return JSON.parse(raw.slice(braceIdx)) as T;
  } catch {
    return null;
  }
}

export function renderLangButton(): string {
  const lang = getLang();
  return `<button type="button" class="btn btn-subtle" data-toggle-lang aria-label="Switch language">${ICONS.globe}<span>${lang === "zh" ? "EN" : "中文"}</span></button>`;
}

export function triggerButtonSpin(button: HTMLElement | null): void {
  if (!button) return;
  button.classList.remove("spin-once");
  void button.offsetWidth;
  button.classList.add("spin-once");
}

export function flashCopyButton(button: HTMLElement | null): void {
  if (!button) return;
  const prevHtml = button.innerHTML;
  button.innerHTML = `<span class="pop-in inline-icon" style="color:var(--fg-ok);">${ICONS.check}</span><span>${escapeHtml(t("copiedShort"))}</span>`;
  window.setTimeout(() => {
    if (button.isConnected) button.innerHTML = prevHtml;
  }, 1400);
}

export function pulseReloaded(elements: (HTMLElement | null | undefined)[]): void {
  for (const el of elements) {
    if (!el) continue;
    el.classList.remove("reloaded-flash");
    void el.offsetWidth;
    el.classList.add("reloaded-flash");
    window.setTimeout(() => el.classList.remove("reloaded-flash"), 420);
  }
}

export function renderModelBadge(model?: string | null): string {
  return `<span class="pill pill-mono pill-model">${escapeHtml(model || "default")}</span>`;
}

const effortLevels = ["low", "medium", "high", "xhigh", "max", "ultra"];

export function renderEffortPips(effort?: string | null, count?: number): string {
  const level = effortLevels.indexOf(effort?.toLowerCase() ?? "") + 1;
  const bars = level
    ? `<span class="effort-bars" aria-hidden="true">${[1, 2, 3, 4]
        .map((i) => `<i class="${i <= Math.min(4, level) ? "on" : ""}" style="height:${4 + i * 2}px"></i>`)
        .join("")}</span>`
    : "";
  return `<span class="pill pill-effort">${escapeHtml(effort || "default")}${bars}${count === undefined || count === null ? "" : ` · ${formatTokens(count)}`}</span>`;
}

export function renderColorizedDiff(diffStat: string): string {
  const lines = diffStat.split("\n").map((line) => {
    const stat = line.match(/^(.*?)(\s+\|\s+)(.*)$/);
    const kind = line.startsWith("+") ? "diff-plus" : line.startsWith("-") ? "diff-minus" : "";
    if (kind) return `<span class="${kind}">${escapeHtml(line)}</span>`;
    const color = (value: string) =>
      escapeHtml(value).replace(
        /\++|\u2212+|-+|\d+\s+(?:insertions?|deletions?)\([+-]\)/g,
        (match) => `<span class="${/[+]/.test(match) ? "diff-plus" : "diff-minus"}">${match}</span>`,
      );
    return stat
      ? `<span class="diff-path">${escapeHtml(stat[1])}</span>${escapeHtml(stat[2])}${color(stat[3])}`
      : color(line);
  });
  return `<pre class="detail-pre">${lines.join("\n")}</pre>`;
}

type VialUsage = Pick<TokenUsage, "input_tokens" | "cached_input_tokens" | "output_tokens">;

export function cacheHitRate(usage: VialUsage): number {
  return usage.input_tokens > 0 ? (100 * usage.cached_input_tokens) / usage.input_tokens : 0;
}

export function renderTokenVial(usage: VialUsage): string {
  const cached = Math.max(0, toFiniteNumber(usage.cached_input_tokens) ?? 0);
  const input = Math.max(0, (toFiniteNumber(usage.input_tokens) ?? 0) - cached);
  const output = Math.max(0, toFiniteNumber(usage.output_tokens) ?? 0);
  const total = Math.max(1, cached + input + output);
  const label = `${t("tokensCached")} ${formatTokens(cached)} · ${t("tokensInput")} ${formatTokens(input)} · ${t("tokensOutput")} ${formatTokens(output)}`;
  return `<div class="vial-track" role="img" aria-label="${escapeHtml(label)}" title="${escapeHtml(label)}">
    <span class="vial-seg-cached" style="width:${(100 * cached) / total}%"></span>
    <span class="vial-seg-input" style="width:${(100 * input) / total}%"></span>
    <span class="vial-seg-output" style="width:${(100 * output) / total}%"></span>
  </div>`;
}

export function renderTokenBreakdown(usage?: TokenUsage | null): string {
  if (!usage) return `<span class="muted">${escapeHtml(t("tokensUnavailable"))}</span>`;
  return [
    [t("tokensTotal"), usage.total_tokens],
    [t("tokensInput"), usage.input_tokens],
    [t("tokensCached"), usage.cached_input_tokens],
    [t("tokensOutput"), usage.output_tokens],
    [t("tokensReasoning"), usage.reasoning_output_tokens],
  ]
    .map(([label, tokens]) => `<span>${escapeHtml(label)} <b class="mono tabular">${(toFiniteNumber(tokens) ?? 0).toLocaleString()}</b></span>`)
    .join("");
}

function splitFilePath(fullPath: string): { dir: string; name: string } {
  const normalized = fullPath.replaceAll("\\", "/");
  const idx = normalized.lastIndexOf("/");
  if (idx === -1) return { dir: "", name: normalized };
  return { dir: normalized.slice(0, idx + 1), name: normalized.slice(idx + 1) };
}

function fileStatusTone(status: string): string {
  const s = status.toUpperCase();
  if (s.includes("A") || s === "??") return "fs-add";
  if (s.includes("D")) return "fs-del";
  return "fs-mod";
}

export function renderFileChips(files?: ChangedFile[]): string {
  if (!files?.length) return "";
  return `<div class="chips">${files
    .map(({ path, status }) => {
      const { dir, name } = splitFilePath(path);
      const badge = status === "??" ? "A" : status.slice(0, 1).toUpperCase() || "M";
      return `<button type="button" class="file-chip" data-file="${escapeHtml(path)}" title="${escapeHtml(t("openFileTitle", { path }))}">
        <span class="file-badge ${fileStatusTone(status)}">${escapeHtml(badge)}</span>
        <span class="file-path">${dir ? `<span class="file-dir">${escapeHtml(dir)}</span>` : ""}<span class="file-name">${escapeHtml(name)}</span></span>
      </button>`;
    })
    .join("")}</div>`;
}

export function renderStepsStrip(steps?: CallStep[], maxCount = 4): string {
  if (!steps?.length) return "";
  const shown = steps.slice(-maxCount);
  return `<div class="steps-strip">${shown
    .map(
      (step, i) => `
      ${i > 0 ? '<span class="step-arrow" aria-hidden="true">→</span>' : ""}
      <span class="step-pill ${i === shown.length - 1 ? "is-latest" : ""}" title="${escapeHtml(step.kind)}">
        <time class="step-time mono tabular" datetime="${escapeHtml(step.ts)}">${escapeHtml(formatClockTime(step.ts))}</time>
        <span>${escapeHtml(step.label)}</span>
      </span>`,
    )
    .join("")}</div>`;
}

let toastTimer: number | undefined;

export function showToast(message: string, persist = false): void {
  let toast = document.getElementById("fg-toast");
  if (!toast) {
    toast = document.createElement("div");
    toast.id = "fg-toast";
    toast.setAttribute("role", "status");
    document.body.append(toast);
  }
  window.clearTimeout(toastTimer);
  toast.hidden = false;
  toast.textContent = message;
  if (!persist) toastTimer = window.setTimeout(() => { toast.hidden = true; }, 3000);
}

async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    // Embedded hosts can deny clipboard API access.
  }
  const focused = document.activeElement;
  const field = document.createElement("textarea");
  field.value = text;
  field.readOnly = true;
  field.style.cssText = "position:fixed;opacity:0";
  document.body.append(field);
  field.select();
  try {
    if (!document.execCommand("copy")) throw new Error("Clipboard unavailable");
  } finally {
    field.remove();
    if (focused instanceof HTMLElement) focused.focus({ preventScroll: true });
  }
}

// 复制文本并在沙箱禁用 Clipboard API 时回退到临时 textarea；返回是否成功
export async function copyWithFeedback(text: string, label: string): Promise<boolean> {
  try {
    await copyText(text);
    showToast(t("copied", { label }));
    return true;
  } catch {
    showToast(t("clipboardUnavailable", { label, value: text }), true);
    return false;
  }
}

function normalizeAbsolutePath(slashPath: string): { prefix: string; segments: string[] } | null {
  if (!slashPath || slashPath.startsWith("//")) return null;
  const driveMatch = slashPath.match(/^([a-z]):\/(.*)$/i);
  let prefix: string;
  let rest: string;
  if (driveMatch) {
    prefix = `${driveMatch[1].toUpperCase()}:/`;
    rest = driveMatch[2];
  } else if (slashPath.startsWith("/")) {
    prefix = "/";
    rest = slashPath.slice(1);
  } else {
    return null;
  }
  const segments: string[] = [];
  for (const part of rest.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (segments.length === 0) return null;
      segments.pop();
    } else {
      segments.push(part);
    }
  }
  return { prefix, segments };
}

function resolveFile(cwd: string, relPath: string): { uri: string; path: string } | null {
  const slash = (value: string) => value.replaceAll("\\", "/");
  const file = slash(relPath);
  const base = slash(cwd);
  // Reject empty paths, drive-relative paths (e.g. C:foo), and UNC paths (//host/share or \\host\share).
  if (!file.trim() || file.startsWith("//") || base.startsWith("//") || /^[a-z]:(?!\/)/i.test(file)) {
    return null;
  }

  const absolute = /^(?:[a-z]:\/|\/)/i;
  let resolved: { prefix: string; segments: string[] } | null = null;

  if (absolute.test(file)) {
    resolved = normalizeAbsolutePath(file);
  } else {
    const baseNorm = normalizeAbsolutePath(base);
    if (!baseNorm) return null;
    // Ensure relative paths cannot escape cwd via '..' traversal.
    const relSegments: string[] = [];
    for (const part of file.split("/")) {
      if (!part || part === ".") continue;
      if (part === "..") {
        if (relSegments.length === 0) return null;
        relSegments.pop();
      } else {
        relSegments.push(part);
      }
    }
    if (relSegments.length === 0) return null;
    resolved = { prefix: baseNorm.prefix, segments: [...baseNorm.segments, ...relSegments] };
  }

  if (!resolved || resolved.segments.length === 0) return null;
  const full = `${resolved.prefix}${resolved.segments.join("/")}`;
  const drive = /^[a-z]:\//i.test(full);
  const encoded = full
    .split("/")
    .map((part, i) => (drive && i === 0 ? part : encodeURIComponent(part)))
    .join("/");
  const url = new URL(`file:${drive ? "///" : "//"}${encoded}`);
  if (url.host) return null;
  const decodedPath = decodeURIComponent(url.pathname);
  return {
    uri: url.href,
    path: drive ? decodedPath.slice(1).replaceAll("/", "\\") : decodedPath,
  };
}

const auxPaneResult = unknownResult();

// 在侧栏文件视图中打开工作区文件；仅支持安全规范化后的本地文件路径，全局视图或失败时回退复制路径
export async function openFileInAuxPane(app: App, cwd: string, relPath: string): Promise<void> {
  let file: ReturnType<typeof resolveFile> = null;
  try {
    file = resolveFile(cwd, relPath);
    if (file) {
      const request = {
        method: "com.google.antigravity/toggle-aux-pane",
        params: { tabType: "fileView", uri: file.uri },
      };
      const result = await app.request(request as unknown as Parameters<App["request"]>[0], auxPaneResult, {
        timeout: 2500,
      });
      // Antigravity 在无侧栏的全局视图或非法 URI 下返回 { isError: true }
      const failed =
        result &&
        typeof result === "object" &&
        (("isError" in result && Boolean((result as { isError?: unknown }).isError)) ||
          ("success" in result && (result as { success?: unknown }).success === false));
      if (failed) {
        throw new Error("File view unavailable");
      }
      showToast(t("openedFileView"));
      return;
    }
  } catch {
    // 不支持扩展方法或全局视图无法打开侧栏时，降级为复制文件路径
  }
  await copyWithFeedback(file?.path || relPath, "Path");
}

// 共用任务中断按钮逻辑：校验 RPC 结果并在失败时恢复按钮可点击态
export async function handleCancelTaskClick(
  app: App,
  button: HTMLButtonElement,
  jobId: string,
  onAfterCancel: () => Promise<void>,
): Promise<void> {
  const prevLabel = button.textContent || t("cancel");
  button.disabled = true;
  button.textContent = t("cancelling");
  try {
    await callToolOrThrow(app, "codex_cancel_task", { job_id: jobId });
    showToast(t("cancelledToast"));
    await onAfterCancel();
  } catch (err) {
    if (button.isConnected) {
      button.disabled = false;
      button.textContent = prevLabel;
    }
    const msg = err instanceof Error ? err.message : String(err);
    showToast(t("cancelFailed", { msg }), true);
  }
}

// Frosted Graphite 双主题基础设计 Token 与组件原子样式
export const FROSTED_BASE_CSS = `
:root {
  --fg-bg: #f5f7fa;
  --fg-surface: #ffffff;
  --fg-surface-2: #f8fafc;
  --fg-surface-soft: #fafbfd;
  --fg-text: var(--color-text-primary, #0f172a);
  --fg-muted: var(--color-text-secondary, #64748b);
  --fg-subtle: var(--color-text-tertiary, #94a3b8);
  --fg-border: rgba(15, 23, 42, 0.075);
  --fg-border-strong: rgba(15, 23, 42, 0.14);
  --fg-accent: #2563eb;
  --fg-accent-ink: #ffffff;
  --fg-ok: #059669;
  --fg-warn: #d97706;
  --fg-err: #dc2626;
  --fg-info: #0284c7;
  --fg-bar-1: #2563eb;
  --fg-bar-2: #10b981;
  --fg-shadow: 0 1px 2px rgba(15, 23, 42, 0.035), 0 6px 18px rgba(15, 23, 42, 0.035);
  --fg-radius: 14px;
  --fg-radius-sm: 10px;
  --fg-mono: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace);
  --fg-sans: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif);
  --fg-scroll-thumb: rgba(15, 23, 42, 0.14);
  --fg-scroll-thumb-hover: rgba(15, 23, 42, 0.28);
}
[data-theme="dark"] {
  --fg-bg: #0f1217;
  --fg-surface: #161a22;
  --fg-surface-2: #1d222c;
  --fg-surface-soft: #1a1f28;
  --fg-text: var(--color-text-primary, #f1f5f9);
  --fg-muted: var(--color-text-secondary, #94a3b8);
  --fg-subtle: var(--color-text-tertiary, #64748b);
  --fg-border: rgba(226, 232, 240, 0.085);
  --fg-border-strong: rgba(226, 232, 240, 0.17);
  --fg-accent: #60a5fa;
  --fg-accent-ink: #0b1120;
  --fg-ok: #34d399;
  --fg-warn: #fbbf24;
  --fg-err: #f87171;
  --fg-info: #38bdf8;
  --fg-bar-1: #60a5fa;
  --fg-bar-2: #34d399;
  --fg-shadow: 0 1px 0 rgba(255, 255, 255, 0.06) inset, 0 10px 28px rgba(0, 0, 0, 0.34);
  --fg-scroll-thumb: rgba(226, 232, 240, 0.16);
  --fg-scroll-thumb-hover: rgba(226, 232, 240, 0.30);
}
* { box-sizing: border-box; scrollbar-width: thin; scrollbar-color: var(--fg-scroll-thumb) transparent; }
html:not([data-ready="1"]) *, html:not([data-ready="1"]) *::before, html:not([data-ready="1"]) *::after { transition: none !important; }
*::-webkit-scrollbar { width: 6px; height: 6px; }
*::-webkit-scrollbar-track { background: transparent; }
*::-webkit-scrollbar-thumb { background: var(--fg-scroll-thumb); border-radius: 999px; }
*::-webkit-scrollbar-thumb:hover { background: var(--fg-scroll-thumb-hover); }
*::-webkit-scrollbar-button { display: none; width: 0; height: 0; }
*::-webkit-scrollbar-corner { background: transparent; }
html, body {
  margin: 0;
  padding: 0;
  width: 100%;
  max-width: 100%;
  overflow-x: hidden;
  background: var(--fg-bg);
  color: var(--fg-text);
  font: 13px/1.5 var(--fg-sans);
  -webkit-font-smoothing: antialiased;
}
#app { width: 100%; min-width: 0; }
.mono { font-family: var(--fg-mono); }
.tabular { font-variant-numeric: tabular-nums; }
.muted { color: var(--fg-muted); }
.subtle { color: var(--fg-subtle); }
.brand-logo { width: 20px; height: 20px; color: var(--fg-accent); flex: none; }
.icon-xs { width: 13px; height: 13px; flex: none; display: inline-block; }
.icon-sm { width: 14px; height: 14px; flex: none; display: inline-block; }
.icon-md { width: 15px; height: 15px; flex: none; display: inline-block; }
.inline-icon { display: inline-flex; align-items: center; }

.fg-shell {
  background: var(--fg-surface);
  border: 1px solid var(--fg-border);
  border-radius: var(--fg-radius);
  box-shadow: var(--fg-shadow);
  min-width: 0;
  transition: transform 180ms cubic-bezier(.22,1,.36,1), border-color 180ms ease, box-shadow 180ms ease;
}
.fg-lift:hover {
  transform: translateY(-1.5px);
  border-color: var(--fg-border-strong);
}
.fg-live-glow {
  border-color: color-mix(in srgb, var(--fg-accent) 30%, var(--fg-border));
  box-shadow: var(--fg-shadow), 0 0 0 1px color-mix(in srgb, var(--fg-accent) 12%, transparent);
}

.shimmer-bar { position: relative; overflow: hidden; }
.shimmer-bar::after {
  content: ""; position: absolute; inset: 0;
  background: linear-gradient(105deg, transparent 20%, rgba(255,255,255,0.42) 50%, transparent 80%);
  transform: translateX(-100%);
  animation: fg-shimmer 2.1s cubic-bezier(.4,0,.2,1) infinite;
}
@keyframes fg-shimmer { 0% { transform: translateX(-100%); } 100% { transform: translateX(120%); } }
.spin-once svg { animation: fg-spin360 560ms cubic-bezier(.34,1.3,.64,1); }
.is-spinning svg { animation: fg-spin360 720ms linear infinite; }
@keyframes fg-spin360 { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
.pop-in { animation: fg-popin 240ms cubic-bezier(.22,1.4,.36,1); }
@keyframes fg-popin { from { transform: scale(0.7); opacity: 0; } to { transform: scale(1); opacity: 1; } }

.top-loader {
  position: relative; height: 2px; width: 100%; overflow: hidden;
  background: transparent; opacity: 0; transition: opacity 180ms ease;
}
.top-loader.is-active { opacity: 1; }
.top-loader::after {
  content: ""; position: absolute; top: 0; bottom: 0; left: -38%; width: 38%;
  border-radius: 999px;
  background: linear-gradient(90deg, transparent, var(--fg-accent), transparent);
  animation: fg-top-slide 1.05s cubic-bezier(.4,0,.2,1) infinite;
}
@keyframes fg-top-slide { 0% { left: -38%; } 100% { left: 100%; } }

.is-reloading {
  position: relative; overflow: hidden;
  opacity: 0.74; transition: opacity 160ms ease;
}
.is-reloading::after {
  content: ""; position: absolute; inset: 0; pointer-events: none;
  background: linear-gradient(105deg, transparent 25%, color-mix(in srgb, var(--fg-accent) 10%, transparent) 50%, transparent 75%);
  transform: translateX(-100%);
  animation: fg-shimmer 1.1s ease-in-out infinite;
}
.reloaded-flash {
  animation: fg-reloaded 400ms ease-out;
}
@keyframes fg-reloaded {
  0% { box-shadow: 0 0 0 1.5px color-mix(in srgb, var(--fg-accent) 42%, transparent); }
  100% { box-shadow: none; }
}

.skeleton {
  border-radius: 8px;
  background: linear-gradient(90deg, var(--fg-surface-2) 25%, color-mix(in srgb, var(--fg-border-strong) 40%, var(--fg-surface-2)) 50%, var(--fg-surface-2) 75%);
  background-size: 200% 100%;
  animation: fg-skel 1.4s ease-in-out infinite;
}
@keyframes fg-skel { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }

.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; min-width: 0; }

.pill {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 2px 9px; border-radius: 999px;
  font-size: 11px; font-weight: 550; line-height: 1.5;
  background: var(--fg-surface-soft);
  border: 1px solid var(--fg-border);
  color: var(--fg-muted);
  white-space: nowrap;
}
.pill-mono { font-family: var(--fg-mono); color: var(--fg-text); }
.pill-run { color: var(--fg-warn); background: color-mix(in srgb, var(--fg-warn) 12%, transparent); border-color: color-mix(in srgb, var(--fg-warn) 26%, transparent); }
.pill-ok { color: var(--fg-ok); background: color-mix(in srgb, var(--fg-ok) 12%, transparent); border-color: color-mix(in srgb, var(--fg-ok) 26%, transparent); }
.pill-err { color: var(--fg-err); background: color-mix(in srgb, var(--fg-err) 12%, transparent); border-color: color-mix(in srgb, var(--fg-err) 26%, transparent); }
.pill-official { color: var(--fg-ok); background: color-mix(in srgb, var(--fg-ok) 10%, transparent); border-color: color-mix(in srgb, var(--fg-ok) 22%, transparent); }

.dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex: none; }
.dot-pulse { animation: fg-pulse 1.6s ease-in-out infinite; }
@keyframes fg-pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: .4; transform: scale(.82); } }

.effort-bars { display: inline-flex; align-items: flex-end; gap: 2px; margin-left: 2px; }
.effort-bars i { display: block; width: 2.5px; border-radius: 1px; background: var(--fg-border-strong); }
.effort-bars i.on { background: var(--fg-text); opacity: 0.82; }

.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 5px;
  padding: 5px 10px; border-radius: 9px;
  border: 1px solid var(--fg-border);
  background: var(--fg-surface);
  color: var(--fg-text);
  font: 550 12px/1.2 var(--fg-sans);
  cursor: pointer;
  transition: background 140ms ease, border-color 140ms ease, opacity 140ms ease, transform 120ms ease;
}
.btn:hover { background: var(--fg-surface-2); border-color: var(--fg-border-strong); }
.btn:active { transform: scale(0.98); }
.btn:disabled { opacity: 0.5; cursor: default; }
.btn-subtle { background: transparent; color: var(--fg-muted); }
.btn-subtle:hover { background: var(--fg-surface-2); color: var(--fg-text); }
.btn-primary, .btn[aria-pressed="true"] {
  background: var(--fg-accent); color: var(--fg-accent-ink); border-color: transparent;
}
.btn-danger { color: var(--fg-err); background: transparent; }
.btn-danger:hover { background: color-mix(in srgb, var(--fg-err) 8%, transparent); border-color: color-mix(in srgb, var(--fg-err) 28%, transparent); }

.segmented {
  display: inline-flex; align-items: center; gap: 2px;
  padding: 3px; border-radius: 10px;
  background: var(--fg-surface-2); border: 1px solid var(--fg-border);
}
.seg-btn {
  padding: 4px 10px; border-radius: 7px; border: 0;
  background: transparent; color: var(--fg-muted);
  font: 550 12px/1.2 var(--fg-sans); cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}
.seg-btn[aria-selected="true"], .seg-btn[aria-pressed="true"] {
  background: var(--fg-surface); color: var(--fg-text);
  box-shadow: 0 1px 2px rgba(0,0,0,0.08);
}

.vial-track {
  display: flex; gap: 2px; height: 6px; border-radius: 999px;
  overflow: hidden; background: var(--fg-surface-2); min-width: 72px;
}
.vial-seg-cached { background: var(--fg-bar-1); }
.vial-seg-input { background: color-mix(in srgb, var(--fg-bar-1) 42%, var(--fg-subtle)); }
.vial-seg-output { background: var(--fg-bar-2); }

.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.file-chip {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 3px 9px 3px 5px; border-radius: 9px;
  border: 1px solid var(--fg-border);
  background: var(--fg-surface-2);
  color: var(--fg-text);
  font: 11.5px/1.3 var(--fg-mono);
  cursor: pointer; max-width: 100%;
  transition: border-color 140ms ease, background 140ms ease;
}
.file-chip:hover { border-color: var(--fg-border-strong); background: var(--fg-surface); }
.file-badge {
  display: inline-flex; align-items: center; justify-content: center;
  width: 18px; height: 18px; border-radius: 5px;
  font-size: 10.5px; font-weight: 700; flex: none;
}
.fs-add { color: var(--fg-ok); background: color-mix(in srgb, var(--fg-ok) 14%, transparent); }
.fs-mod { color: var(--fg-info); background: color-mix(in srgb, var(--fg-info) 14%, transparent); }
.fs-del { color: var(--fg-err); background: color-mix(in srgb, var(--fg-err) 14%, transparent); }
.file-path { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.file-dir { color: var(--fg-subtle); }
.file-name { color: var(--fg-text); font-weight: 600; }

.steps-strip { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; min-width: 0; }
.step-arrow { color: var(--fg-subtle); font-size: 11px; flex: none; }
.step-pill {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 2px 8px; border-radius: 8px;
  background: var(--fg-surface-2); border: 1px solid var(--fg-border);
  color: var(--fg-muted); font-size: 11px; max-width: 100%; min-width: 0; overflow: hidden;
}
.step-pill > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.step-pill.is-latest { color: var(--fg-text); border-color: var(--fg-border-strong); }
.step-time { color: var(--fg-subtle); font-size: 10px; flex: none; }

.detail-pre {
  margin: 0; padding: 10px 12px; border-radius: var(--fg-radius-sm);
  background: var(--fg-surface-2); border: 1px solid var(--fg-border);
  font: 11.5px/1.55 var(--fg-mono); overflow-x: auto; white-space: pre-wrap; overflow-wrap: anywhere;
}
.diff-plus { color: var(--fg-ok); }
.diff-minus { color: var(--fg-err); }
.diff-path { color: var(--fg-text); font-weight: 600; }

.md-body {
  padding: 10px 12px; border-radius: var(--fg-radius-sm);
  background: var(--fg-surface-2); border: 1px solid var(--fg-border);
  font-size: 12.5px; line-height: 1.6; color: var(--fg-text);
  display: grid; grid-template-columns: minmax(0, 1fr); gap: 7px; min-width: 0; overflow-wrap: anywhere;
}
.md-body p, .md-body ul { margin: 0; }
.md-body ul { padding-left: 18px; display: grid; gap: 3px; color: var(--fg-muted); }
.md-h { font-weight: 650; font-size: 12.5px; color: var(--fg-text); }
.md-code {
  font-family: var(--fg-mono); font-size: 11.5px;
  padding: 1px 5px; border-radius: 5px;
  background: var(--fg-surface); border: 1px solid var(--fg-border);
}

.tokens { display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 11.5px; color: var(--fg-muted); }
.tokens b { color: var(--fg-text); font-weight: 600; }

#fg-toast {
  position: fixed; right: 14px; bottom: 14px; z-index: 50;
  padding: 7px 12px; border-radius: 10px;
  background: var(--fg-text); color: var(--fg-bg);
  font-size: 12px; font-weight: 550; box-shadow: 0 8px 24px rgba(0,0,0,0.22);
}
`;
