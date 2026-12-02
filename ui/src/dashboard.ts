import { App } from "@modelcontextprotocol/ext-apps";
import { onLangChange, t, toggleLang } from "./i18n.js";
import { ICONS, stepKindIcon } from "./icons.js";
import { renderLightMarkdown } from "./markdown.js";
import { ParticleOrb, phaseBadgeLabel, phaseColor, phaseTitle, resolveOrbPhase, type OrbState } from "./particle-orb.js";
import {
  applyThemeFromContext,
  callToolOrThrow,
  CODEX_MARK_SVG,
  copyWithFeedback,
  escapeHtml,
  extractStructuredPayload,
  flashCopyButton,
  formatClockTime,
  formatDuration,
  formatElapsed,
  formatTokens,
  FROSTED_BASE_CSS,
  handleCancelTaskClick,
  isTelemetrySnapshot,
  openFileInAuxPane,
  pulseReloaded,
  renderColorizedDiff,
  renderEffortPips,
  renderFileChips,
  renderLangButton,
  renderModelBadge,
  renderStepsStrip,
  renderTokenBreakdown,
  renderTokenVial,
  SHIELD_SVG,
  shortCwd,
  showToast,
  toFiniteNumber,
  triggerButtonSpin,
  type HealthPayload,
  type ModelListPayload,
  type QuotaPayload,
  type QuotaWindow,
  type TelemetryDay,
  type TelemetryRecord,
  type TelemetrySnapshot,
  type ThreadListPayload,
} from "./shared.js";

// 全局 Codex Monitor 仪表盘样式（含 container 查询自适应断点）
const DASHBOARD_CSS = `
${FROSTED_BASE_CSS}
body { padding: clamp(10px, 2vw, 20px); }
.dash-wrap { container-type: inline-size; width: 100%; max-width: 1080px; margin: 0 auto; min-width: 0; }
.dash { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; min-width: 0; }
.dash > * { min-width: 0; }
.dash h1, .dash h2, .dash h3, .dash p { margin: 0; }
.topbar-inner { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px 12px; padding: 12px 15px; }
.brand h1 { font-size: 15.5px; font-weight: 700; letter-spacing: -0.01em; }
.topbar-tabs { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 0 15px; border-top: 1px solid var(--fg-border); }
.nav-tabs { display: flex; gap: 18px; }
.nav-tab {
  position: relative; display: inline-flex; align-items: center; gap: 6px;
  padding: 9px 2px; border: 0; background: transparent;
  color: var(--fg-muted); font: 550 12.5px/1.2 var(--fg-sans); cursor: pointer;
  transition: color 150ms ease;
}
.nav-tab:hover { color: var(--fg-text); }
.nav-tab[aria-selected="true"] { color: var(--fg-text); font-weight: 650; }
.nav-tab[aria-selected="true"]::after {
  content: ""; position: absolute; left: 0; right: 0; bottom: -1px; height: 2px;
  border-radius: 2px; background: var(--fg-accent);
}
.dashboard-tab { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; min-width: 0; }
.dashboard-tab > * { min-width: 0; }
.dashboard-tab[hidden] { display: none !important; }
#live-overview:empty { display: none; }
.section { display: grid; grid-template-columns: minmax(0, 1fr); gap: 11px; padding: 14px 15px; min-width: 0; }
.section > * { min-width: 0; }
.section-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px 12px; }
.section-title { display: inline-flex; align-items: center; gap: 7px; }
.section-title .icon-md, .section-title .icon-sm { color: var(--fg-accent); opacity: 0.9; }
.section h2 { font-size: 13px; font-weight: 650; letter-spacing: -0.005em; }

.kpi-grid { display: grid; gap: 10px; grid-template-columns: repeat(4, minmax(0, 1fr)); }
.kpi-card { display: grid; grid-template-columns: minmax(0, 1fr); align-content: start; gap: 4px; padding: 13px 14px; min-width: 0; }
.kpi-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.kpi-card h2 { color: var(--fg-muted); font-size: 11.5px; font-weight: 600; }
.kpi-icon { color: var(--fg-muted); opacity: 0.48; transition: opacity 180ms ease, color 180ms ease, transform 180ms ease; }
.kpi-card:hover .kpi-icon { opacity: 0.95; color: var(--fg-accent); transform: scale(1.07); }
.kpi-value { font: 700 20px/1.2 var(--fg-mono); overflow-wrap: anywhere; padding-top: 2px; }
.kpi-model { font-size: 15px; }
.kpi-foot { font-size: 11.5px; color: var(--fg-subtle); }
.kpi-card .vial-track { margin: 4px 0 2px; }

.bento { display: grid; gap: 12px; grid-template-columns: minmax(0, 7fr) minmax(0, 5fr); align-items: stretch; }
.bento-col { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; min-width: 0; }
#overview-chart { height: 100%; }
#overview-chart > .section { height: 100%; display: flex; flex-direction: column; }

.call, .local-model, .thread, .hist-row {
  min-width: 0; padding: 10px 12px;
  border: 1px solid var(--fg-border); border-radius: var(--fg-radius-sm);
  background: var(--fg-surface-2);
}
.call { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; border-color: color-mix(in srgb, var(--fg-warn) 32%, var(--fg-border)); }
.call-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px 10px; min-width: 0; }
.call p, .hist-body p, .local-model p { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; }
.call-meta { font-size: 11.5px; color: var(--fg-muted); }

.orb-hero { display: grid; grid-template-columns: minmax(0, 1fr); gap: 11px; padding: 14px 15px; min-width: 0; overflow: hidden; }
.orb-hero > * { min-width: 0; }
.orb-hero-top { display: flex; align-items: center; gap: 12px; min-width: 0; }
.orb-canvas-wrap { width: 42px; height: 42px; flex: none; display: grid; place-items: center; }
.orb-head-info { flex: 1; min-width: 0; display: grid; grid-template-columns: minmax(0, 1fr); gap: 3px; }
.orb-title-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
.orb-title-left { display: inline-flex; align-items: center; gap: 7px; min-width: 0; }
.orb-title { font-size: 14px; font-weight: 650; color: var(--fg-text); letter-spacing: -0.01em; }
.phase-chip {
  display: inline-flex; align-items: center; padding: 1.5px 8px; border-radius: 999px;
  font-size: 11px; font-weight: 600;
}
.orb-pct {
  font-size: 12px; color: var(--fg-muted); flex: 0 1 auto;
  min-width: 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.orb-sub { font-size: 11.5px; color: var(--fg-muted); min-width: 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.dot-progress { display: flex; align-items: center; gap: 6px; padding: 2px 0; min-width: 0; width: 100%; }
.dot-pill {
  height: 6px; border-radius: 999px;
  background: var(--fg-text); opacity: 0.72;
  transition: width 280ms cubic-bezier(.22,1,.36,1), background 200ms ease;
}
.dot-ticks { display: flex; flex: 1; min-width: 0; justify-content: space-between; align-items: center; gap: 4px; }
.dot-tick { width: 3.5px; height: 3.5px; border-radius: 50%; background: var(--fg-border-strong); flex: none; }

.orb-step-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 3px; min-width: 0; }
.orb-step-item {
  display: flex; align-items: center; gap: 8px; min-width: 0; overflow: hidden;
  padding: 5px 8px; border-radius: 8px;
  font-size: 12px; color: var(--fg-muted);
}
.orb-step-item.is-active { background: var(--fg-surface-2); color: var(--fg-text); font-weight: 550; }
.orb-step-icon { width: 15px; height: 15px; flex: none; display: grid; place-items: center; }
.orb-step-icon.is-pulse { animation: fg-step-pulse 1.5s ease-in-out infinite; }
@keyframes fg-step-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.42; } }
.orb-step-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.orb-step-ts { flex: none; font-size: 10.5px; }
.orb-hero-foot {
  display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 4px 8px; min-width: 0;
  padding-top: 8px; border-top: 1px solid var(--fg-border);
  font-size: 11.5px; color: var(--fg-subtle);
}

.chart-stage { position: relative; flex: 1; display: flex; flex-direction: column; padding: 18px 0 4px; min-height: 176px; }
.chart-gridlines {
  position: absolute; left: 0; right: 0; top: 36px; bottom: 26px;
  display: flex; flex-direction: column; justify-content: space-between; pointer-events: none;
}
.chart-gridlines i { display: block; border-top: 1px dashed var(--fg-border); }
.chart-bars { position: relative; z-index: 1; flex: 1; display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 8px; align-items: end; }
.chart-col { position: relative; display: flex; flex-direction: column; align-items: center; justify-content: flex-end; gap: 6px; height: 100%; }
.chart-val { font-size: 11px; color: var(--fg-subtle); }
.chart-col.is-today .chart-val { color: var(--fg-text); font-weight: 650; }
.chart-bar-wrap { width: 100%; flex: 1; min-height: 110px; display: flex; align-items: flex-end; justify-content: center; }
.chart-bar {
  width: 100%; max-width: 28px; border-radius: 7px 7px 3px 3px;
  background: linear-gradient(180deg, color-mix(in srgb, var(--fg-bar-1) 56%, var(--fg-surface-2)), color-mix(in srgb, var(--fg-bar-1) 34%, var(--fg-surface-2)));
  transition: height 260ms cubic-bezier(.22,1,.36,1), filter 160ms ease, transform 160ms ease;
}
.chart-col.is-today .chart-bar {
  background: linear-gradient(180deg, var(--fg-bar-1), color-mix(in srgb, var(--fg-bar-1) 78%, #1d4ed8));
}
.chart-col:hover .chart-bar { filter: brightness(1.1); transform: scaleX(1.06); }
.chart-day { font-size: 11px; color: var(--fg-subtle); }
.chart-tooltip {
  position: absolute; bottom: calc(100% + 6px); left: 50%;
  transform: translateX(-50%) translateY(4px);
  opacity: 0; pointer-events: none; z-index: 30;
  width: max-content; max-width: min(230px, 68cqw); white-space: normal;
  padding: 7px 10px; border-radius: 10px;
  background: color-mix(in srgb, var(--fg-surface) 94%, transparent);
  backdrop-filter: blur(10px);
  border: 1px solid var(--fg-border-strong);
  box-shadow: 0 10px 26px rgba(0, 0, 0, 0.18);
  color: var(--fg-text); font-size: 11px; line-height: 1.45;
  transition: opacity 150ms ease, transform 150ms cubic-bezier(.22,1,.36,1);
}
.chart-col:hover .chart-tooltip { opacity: 1; transform: translateX(-50%) translateY(0); }
/* 靠左右边缘的柱条向内锚定提示框，避免 400px 窄屏下产生横向溢出与裁切 */
.chart-col:nth-child(-n+2) .chart-tooltip { left: 0; transform: translateY(4px); }
.chart-col:nth-child(-n+2):hover .chart-tooltip { transform: translateY(0); }
.chart-col:nth-last-child(-n+2) .chart-tooltip { left: auto; right: 0; transform: translateY(4px); }
.chart-col:nth-last-child(-n+2):hover .chart-tooltip { transform: translateY(0); }
.btn-danger.is-armed {
  background: color-mix(in srgb, var(--fg-err) 14%, transparent);
  border-color: color-mix(in srgb, var(--fg-err) 45%, transparent);
}

.model-row { display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; min-width: 0; }
.model-row + .model-row { border-top: 1px solid var(--fg-border); padding-top: 10px; }
.bar-track { height: 6px; border-radius: 999px; overflow: hidden; background: var(--fg-surface-2); }
.bar-fill { height: 100%; border-radius: inherit; background: var(--fg-bar-1); transition: width 260ms ease; }

.health-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 7px; font-size: 12px; min-width: 0; }
.health-row { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; min-width: 0; }
.health-key { color: var(--fg-subtle); flex: none; }
.health-val { color: var(--fg-text); text-align: right; overflow-wrap: anywhere; min-width: 0; }

.quota-grid { display: grid; gap: 12px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.quota-item {
  display: flex; align-items: center; gap: 13px; padding: 12px 14px; min-width: 0;
  border-radius: var(--fg-radius-sm);
  background: var(--fg-surface-soft); border: 1px solid var(--fg-border);
}
.quota-ring { width: 28px; height: 28px; flex: none; }
.quota-body { flex: 1; min-width: 0; display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; }
.quota-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
.quota-name { font-size: 12px; font-weight: 600; color: var(--fg-muted); }
.quota-rem { font-size: 15.5px; font-weight: 700; color: var(--fg-text); }
.quota-bar { height: 6px; border-radius: 999px; overflow: hidden; background: var(--fg-surface); border: 1px solid var(--fg-border); }
.quota-fill { height: 100%; border-radius: inherit; transition: width 320ms cubic-bezier(.22,1,.36,1); }
.quota-fill.q-ok { background: var(--fg-bar-1); }
.quota-fill.q-warn { background: var(--fg-warn); }
.quota-fill.q-err { background: var(--fg-err); }
.quota-foot { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 11px; color: var(--fg-subtle); }
.quota-meta { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; font-size: 11.5px; color: var(--fg-subtle); }

.filters { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.filters input, .filters select {
  min-width: 0; border: 1px solid var(--fg-border); border-radius: 9px;
  padding: 6px 10px; background: var(--fg-bg); color: var(--fg-text); font: inherit;
}
.filters input { flex: 1 1 180px; }
.filters select { max-width: 190px; }

.history-list, .live-list, .thread-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; min-width: 0; }
.model-grid { display: grid; gap: 10px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr)); }
.hist-row summary { cursor: pointer; list-style: none; }
.hist-row summary::-webkit-details-marker { display: none; }
.hist-body { display: grid; grid-template-columns: minmax(0, 1fr); gap: 9px; margin-top: 10px; border-top: 1px solid var(--fg-border); padding-top: 10px; min-width: 0; }
.local-model, .thread { display: grid; grid-template-columns: minmax(0, 1fr); align-content: start; gap: 6px; min-width: 0; }
.local-model h3 { font-size: 12.5px; }
.notice { color: var(--fg-muted); font-size: 12px; padding: 6px 0; }
.error { color: var(--fg-err); font-size: 12px; overflow-wrap: anywhere; }
#telemetry-error:empty { display: none; }

@container (max-width: 680px) {
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .bento, .quota-grid { grid-template-columns: minmax(0, 1fr); }
}
@container (max-width: 520px) {
  .hide-narrow { display: none !important; }
  .topbar-inner { padding: 10px 12px; }
  .section { padding: 12px; }
}
`;

type Tab = "overview" | "timeline" | "system";
type TypeFilter = "all" | "task" | "ask" | "failed" | "files";
type ChartMetric = "calls" | "tokens";

let activeTab: Tab = "overview";
let chartMetric: ChartMetric = "calls";
const expandedCallIds = new Set<string>();
let searchQuery = "";
let modelFilter = "";
let typeFilter: TypeFilter = "all";
let autoRefresh = true;
let snapshot: TelemetrySnapshot | null = null;
let healthData: HealthPayload | null = null;
let quotaData: QuotaPayload | null = null;
let modelsData: ModelListPayload | null = null;
let threadsData: ThreadListPayload | null = null;
let systemLoaded = false;

// 局部 DOM 签名缓存与实时时钟句柄，避免高频轮询全量重绘导致闪烁
const domSig = new Map<string, string>();
const activeClocks = new Map<string, number>();
const confirmTimers = new Map<string, number>();
let orbInstance: ParticleOrb | null = null;
let activeOrbPhase: OrbState = "idle";

// 初始化 MCP App SDK 实例并注入仪表盘样式表
const app = new App({ name: "Codex Monitor", version: "1.1.1" }, {});
const style = document.createElement("style");
style.textContent = DASHBOARD_CSS;
document.head.append(style);
const root = document.getElementById("app") as HTMLDivElement;

// 清理所有挂起的二次确认按钮定时器（切 Tab 或重建骨架时调用）
function clearConfirmTimers(): void {
  confirmTimers.forEach((timerId) => window.clearTimeout(timerId));
  confirmTimers.clear();
}

// 将耗时更新安全应用到指定容器（仅当签名变更时替换 innerHTML）
function setHtmlIfChanged(id: string, sig: string, html: string): void {
  if (domSig.get(id) === sig) return;
  const el = document.getElementById(id);
  if (!el) return;
  el.innerHTML = html;
  domSig.set(id, sig);
}

function mountOrb(): void {
  orbInstance?.destroy();
  orbInstance = null;
  const canvas = document.getElementById("codex-orb") as HTMLCanvasElement | null;
  if (canvas) {
    try {
      orbInstance = new ParticleOrb(canvas, 40, 26);
    } catch {
      orbInstance = null;
    }
  }
}

function renderQuotaSkeleton(): string {
  return `<section class="fg-shell section">
    <div class="section-head">
      <span class="section-title">${ICONS.gauge}<h2>${escapeHtml(t("quotaTitle"))}</h2></span>
      <div class="skeleton" style="height:22px;width:132px;border-radius:999px;"></div>
    </div>
    <div class="quota-grid">
      ${[0, 1]
        .map(
          () => `<div class="quota-item">
        <div class="skeleton" style="width:28px;height:28px;border-radius:50%;flex:none;"></div>
        <div class="quota-body">
          <div style="display:flex;justify-content:space-between;gap:8px;">
            <div class="skeleton" style="height:12px;width:72px;"></div>
            <div class="skeleton" style="height:15px;width:64px;"></div>
          </div>
          <div class="skeleton" style="height:6px;width:100%;border-radius:999px;"></div>
          <div style="display:flex;justify-content:space-between;gap:8px;">
            <div class="skeleton" style="height:11px;width:48px;"></div>
            <div class="skeleton" style="height:11px;width:78px;"></div>
          </div>
        </div>
      </div>`,
        )
        .join("")}
    </div>
  </section>`;
}

function renderSkeletonKpis(): string {
  return `<div class="kpi-grid">${Array.from(
    { length: 4 },
    () => `<div class="fg-shell kpi-card">
      <div class="skeleton" style="height:12px;width:58%;"></div>
      <div class="skeleton" style="height:24px;width:72%;margin-top:4px;"></div>
      <div class="skeleton" style="height:11px;width:48%;margin-top:4px;"></div>
    </div>`,
  ).join("")}</div>`;
}

// 渲染仪表盘顶栏、选项卡与容器骨架
function renderShell(): void {
  clearConfirmTimers();
  domSig.clear();
  const tabs: [Tab, string, string][] = [
    ["overview", t("tabOverview"), ICONS.overview],
    ["timeline", t("tabTimeline"), ICONS.history],
    ["system", t("tabSystem"), ICONS.sliders],
  ];
  const filters: [TypeFilter, string][] = [
    ["all", t("filterAll")],
    ["task", t("filterTask")],
    ["ask", t("filterAsk")],
    ["failed", t("filterFailed")],
    ["files", t("filterFiles")],
  ];

  root.innerHTML = `
    <div class="dash-wrap">
      <main class="dash">
        <header class="fg-shell" style="overflow:hidden;">
          <div class="topbar-inner">
            <div class="controls brand">
              ${CODEX_MARK_SVG}
              <h1>${escapeHtml(t("monitorTitle"))}</h1>
              <span id="top-status"></span>
              <span class="pill pill-official hide-narrow" title="${escapeHtml(t("officialBadgeTitle"))}">
                ${SHIELD_SVG} ${escapeHtml(t("officialBadge"))}
              </span>
            </div>
            <div class="controls">
              ${renderLangButton()}
              <button type="button" class="btn" id="auto" aria-pressed="${autoRefresh}">${escapeHtml(autoRefresh ? t("autoOn") : t("autoOff"))}</button>
              <button type="button" class="btn" id="refresh">${ICONS.refresh}<span>${escapeHtml(t("refresh"))}</span></button>
              <button type="button" class="btn btn-danger hide-narrow" id="clear">${ICONS.trash}<span>${escapeHtml(t("clearHistory"))}</span></button>
            </div>
          </div>
          <div class="topbar-tabs">
            <div class="nav-tabs" role="tablist" aria-label="${escapeHtml(t("monitorTitle"))}">
              ${tabs
                .map(
                  ([id, label, icon]) => `<button type="button" class="nav-tab" role="tab" data-tab="${id}"
                aria-selected="${id === activeTab}">${icon}<span>${escapeHtml(label)}</span></button>`,
                )
                .join("")}
            </div>
          </div>
          <div class="top-loader" id="top-loader" aria-hidden="true"></div>
        </header>

        <div class="error" id="telemetry-error" role="status"></div>

        <div class="dashboard-tab" id="tab-overview" ${activeTab !== "overview" ? "hidden" : ""}>
          <section class="fg-shell orb-hero" id="orb-hero">
            <div class="orb-hero-top">
              <div class="orb-canvas-wrap"><canvas id="codex-orb" aria-hidden="true"></canvas></div>
              <div class="orb-head-info">
                <div class="orb-title-row">
                  <span class="orb-title-left">
                    <span class="orb-title" id="orb-title">${escapeHtml(t("orbIdle"))}</span>
                    <span class="phase-chip" id="orb-phase-chip"></span>
                  </span>
                  <span class="orb-pct mono tabular" id="orb-pct"></span>
                </div>
                <div class="orb-sub" id="orb-sub">${escapeHtml(t("orbIdleSub"))}</div>
              </div>
            </div>
            <div id="orb-progress"></div>
            <div id="orb-steps"></div>
            <div class="orb-hero-foot mono tabular" id="orb-foot"></div>
          </section>
          <div id="live-overview"></div>
          <div id="overview-quota">${quotaData ? renderQuotaCard() : renderQuotaSkeleton()}</div>
          <div id="overview-kpis">${renderSkeletonKpis()}</div>
          <div class="bento">
            <div class="bento-col">
              <div id="overview-chart"></div>
            </div>
            <div class="bento-col">
              <div id="overview-models"></div>
              <div id="overview-health"></div>
            </div>
          </div>
        </div>

        <section class="dashboard-tab fg-shell section" id="tab-timeline" ${activeTab !== "timeline" ? "hidden" : ""}>
          <div class="section-head">
            <span class="section-title">${ICONS.history}<h2>${escapeHtml(t("timelineTitle"))}</h2></span>
            <div class="controls">
              <span class="mono tabular muted" id="history-count"></span>
              <button type="button" class="btn btn-subtle" id="export-json">${ICONS.download}<span>${escapeHtml(t("exportJson"))}</span></button>
            </div>
          </div>
          <div class="filters">
            <input type="search" id="history-search" value="${escapeHtml(searchQuery)}" placeholder="${escapeHtml(t("searchPlaceholder"))}">
            <select id="history-model"><option value="">${escapeHtml(t("allModels"))}</option></select>
            <div class="controls">
              ${filters
                .map(
                  ([id, label]) => `<button type="button" class="btn" data-filter="${id}" aria-pressed="${id === typeFilter}">${escapeHtml(label)}</button>`,
                )
                .join("")}
            </div>
          </div>
          <div id="history-list" class="history-list"></div>
          <p id="history-empty" class="notice" hidden>${escapeHtml(t("timelineEmpty"))}</p>
        </section>

        <div class="dashboard-tab" id="tab-system" ${activeTab !== "system" ? "hidden" : ""}>
          <section class="fg-shell section">
            <div class="section-head">
              <span class="section-title">${SHIELD_SVG}<h2>${escapeHtml(t("healthTitle"))}</h2></span>
              <button type="button" class="btn" id="refresh-health">${ICONS.refresh}<span>${escapeHtml(t("healthRefresh"))}</span></button>
            </div>
            <div id="system-health"></div>
          </section>
          <section class="fg-shell section">
            <span class="section-title">${ICONS.layers}<h2>${escapeHtml(t("localModelsTitle"))}</h2></span>
            <div id="local-models"></div>
          </section>
          <section class="fg-shell section">
            <div class="section-head">
              <span class="section-title">${ICONS.terminal}<h2>${escapeHtml(t("threadsTitle"))}</h2></span>
              <button type="button" class="btn btn-danger" id="reset">${ICONS.refresh}<span>${escapeHtml(t("resetServer"))}</span></button>
            </div>
            <div id="thread-list" class="thread-list"></div>
          </section>
        </div>
      </main>
    </div>`;

  mountOrb();
  bindInputEvents();
  renderAllData();
}

function miniRingSvg(usedPct: number, toneColor: string): string {
  const r = 11;
  const c = 2 * Math.PI * r;
  const offset = c * (1 - usedPct / 100);
  return `<svg class="quota-ring" viewBox="0 0 28 28" aria-hidden="true">
    <circle cx="14" cy="14" r="${r}" fill="none" stroke="var(--fg-border-strong)" stroke-width="2.5" opacity="0.45"/>
    <circle cx="14" cy="14" r="${r}" fill="none" stroke="${toneColor}" stroke-width="2.5"
      stroke-linecap="round" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${offset.toFixed(1)}"
      transform="rotate(-90 14 14)" style="transition:stroke-dashoffset 360ms cubic-bezier(.22,1,.36,1);"/>
  </svg>`;
}

function formatResetLabel(resetsAt?: number | null, isWeekly = false): string {
  const ts = toFiniteNumber(resetsAt);
  if (!ts) return "";
  const nowSec = Math.floor(Date.now() / 1000);
  const diffSec = Math.max(0, ts - nowSec);
  if (!isWeekly && diffSec < 24 * 3600) {
    const h = Math.floor(diffSec / 3600);
    const m = Math.floor((diffSec % 3600) / 60);
    const span = h > 0 ? `${h}h ${m}m` : `${Math.max(1, m)}m`;
    return t("quotaResetIn", { time: span });
  }
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  const stamp = `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return t("quotaResetAt", { time: stamp });
}

function renderQuotaWindow(label: string, win: QuotaWindow | null | undefined, isWeekly: boolean): string {
  if (!win) return "";
  const rem = Math.max(0, Math.min(100, toFiniteNumber(win.remaining_percent) ?? 0));
  const used = Math.max(0, Math.min(100, toFiniteNumber(win.used_percent) ?? 0));
  const toneClass = used >= 90 ? "q-err" : used >= 70 ? "q-warn" : "q-ok";
  const toneColor = used >= 90 ? "var(--fg-err)" : used >= 70 ? "var(--fg-warn)" : "var(--fg-bar-1)";
  const resetText = formatResetLabel(win.resets_at, isWeekly);
  return `
    <div class="quota-item">
      ${miniRingSvg(used, toneColor)}
      <div class="quota-body">
        <div class="quota-top">
          <span class="quota-name">${escapeHtml(label)}</span>
          <span class="quota-rem mono tabular">${escapeHtml(t("quotaRemaining", { pct: rem }))}</span>
        </div>
        <div class="quota-bar"><div class="quota-fill ${toneClass}" style="width:${used}%"></div></div>
        <div class="quota-foot mono tabular">
          <span>${escapeHtml(t("quotaUsed", { pct: used }))}</span>
          <span>${escapeHtml(resetText)}</span>
        </div>
      </div>
    </div>`;
}

function renderQuotaCard(): string {
  const q = quotaData;
  if (!q) return renderQuotaSkeleton();
  if (q.mode === "api_key") {
    return `<section class="fg-shell section">
      <div class="section-head"><span class="section-title">${ICONS.gauge}<h2>${escapeHtml(t("quotaTitle"))}</h2></span><span class="pill">API Key</span></div>
      <p class="notice">${escapeHtml(t("quotaApiKey"))}</p>
    </section>`;
  }
  if (!q.available) {
    return `<section class="fg-shell section">
      <div class="section-head">
        <span class="section-title">${ICONS.gauge}<h2>${escapeHtml(t("quotaTitle"))}</h2></span>
        <button type="button" class="btn btn-subtle" id="refresh-quota">${ICONS.refresh}<span>${escapeHtml(t("quotaRefresh"))}</span></button>
      </div>
      <p class="notice">${escapeHtml(t("quotaUnavailable"))}</p>
    </section>`;
  }
  const plan = (q.plan_type || "ChatGPT").toUpperCase();
  const resetCredits = toFiniteNumber(q.reset_credits_available);
  const credits = resetCredits ? t("quotaCredits", { n: resetCredits }) : "";
  return `
    <section class="fg-shell section">
      <div class="section-head">
        <span class="section-title">${ICONS.gauge}<h2>${escapeHtml(t("quotaTitle"))}</h2></span>
        <div class="controls">
          <span class="pill pill-official">${SHIELD_SVG} ${escapeHtml(t("quotaSource", { plan }))}</span>
          <button type="button" class="btn btn-subtle" id="refresh-quota">${ICONS.refresh}<span>${escapeHtml(t("quotaRefresh"))}</span></button>
        </div>
      </div>
      <div class="quota-grid">
        ${renderQuotaWindow(t("quota5h"), q.primary, false)}
        ${renderQuotaWindow(t("quotaWeekly"), q.secondary, true)}
      </div>
      ${credits ? `<div class="quota-meta"><span>${escapeHtml(credits)}</span></div>` : ""}
    </section>`;
}

function renderHealthCard(compact: boolean): string {
  const h = healthData;
  const authLabel = !h
    ? t("healthChecking")
    : h.auth_mode === "api_key"
      ? t("healthAuthApiKey")
      : t("healthAuthChatgpt");
  const badge = !h
    ? `<span class="pill">${escapeHtml(t("healthChecking"))}</span>`
    : h.ok
      ? `<span class="pill pill-official">${SHIELD_SVG} ${escapeHtml(t("healthVerified"))}</span>`
      : `<span class="pill pill-err">${escapeHtml(t("healthDegraded"))}</span>`;

  const rows: [string, string, boolean][] = [
    [t("healthProtocol"), h?.protocol || "codex app-server --stdio", true],
    [t("healthAuth"), authLabel, false],
    [t("healthProxy"), t("healthProxyNone"), false],
    [t("healthTelemetry"), t("healthTelemetryLocal"), false],
  ];
  if (!compact && h) {
    rows.push(
      [t("healthBinary"), h.codex_exe || "—", true],
      [t("healthPython"), `Python ${h.python_version || "—"} · v${h.server_version || "1.1.1"}`, true],
    );
    if (h.ui_bundles) {
      const bSummary = Object.entries(h.ui_bundles)
        .map(([k, v]) => `${k}.html (${v.exists ? `${Math.round((toFiniteNumber(v.size_bytes) ?? 0) / 1024)}KB` : "missing"})`)
        .join(" · ");
      rows.push([t("healthBundles"), bSummary, true]);
    }
  }

  return `
    <div class="${compact ? "fg-shell section" : ""}">
      ${compact ? `<div class="section-head"><span class="section-title">${SHIELD_SVG}<h2>${escapeHtml(t("healthTitle"))}</h2></span>${badge}</div>` : `<div class="controls" style="margin-bottom:8px;">${badge}</div>`}
      <div class="health-list">
        ${rows
          .map(
            ([k, v, mono]) => `<div class="health-row">
          <span class="health-key">${escapeHtml(k)}</span>
          <span class="health-val ${mono ? "mono" : ""}">${escapeHtml(v)}</span>
        </div>`,
          )
          .join("")}
      </div>
      ${h?.errors?.length ? `<div class="error" style="margin-top:8px;">${escapeHtml(h.errors.join(" | "))}</div>` : ""}
    </div>`;
}

function renderLive(calls: TelemetryRecord[]): string {
  if (!calls.length) return "";
  return `<section class="fg-shell section">
    <h2>${escapeHtml(t("liveTitle"))}</h2>
    <div class="live-list">${calls
      .map(
        (call) => `
      <article class="call">
        <div class="call-head">
          <div class="controls">
            <span class="pill pill-run"><span class="dot dot-pulse"></span>${escapeHtml(call.tool)}</span>
            ${renderModelBadge(call.model)}${renderEffortPips(call.reasoning_effort)}
          </div>
            <div class="controls mono tabular call-meta">
            <span>${escapeHtml(shortCwd(call.cwd))}</span>
            <span data-clock="${escapeHtml(call.call_id)}">${formatElapsed(call.elapsed_ms)}</span>
            ${call.job_id ? `<button type="button" class="btn btn-danger" data-cancel="${escapeHtml(call.job_id)}">${escapeHtml(t("cancel"))}</button>` : ""}
          </div>
        </div>
        ${call.prompt_preview ? `<p>${escapeHtml(call.prompt_preview)}</p>` : ""}
        ${call.steps?.length ? renderStepsStrip(call.steps, 5) : call.progress_note ? `<p class="muted">${escapeHtml(call.progress_note)}</p>` : ""}
      </article>`,
      )
      .join("")}</div>
  </section>`;
}

// 渲染近 7 天调用量与 Token 趋势柱状图
function renderChart(days: TelemetryDay[]): string {
  if (!days.length) {
    return `<section class="fg-shell section">
      <span class="section-title">${ICONS.chart}<h2>${escapeHtml(t("chartTitle"))}</h2></span>
      <p class="notice">${escapeHtml(t("chartEmpty"))}</p>
    </section>`;
  }
  const vals = days.map((d) => (chartMetric === "calls" ? (toFiniteNumber(d.calls) ?? 0) : (toFiniteNumber(d.tokens) ?? 0)));
  const maxVal = Math.max(1, ...vals);
  const lastIdx = days.length - 1;
  return `<section class="fg-shell section">
    <div class="section-head">
      <span class="section-title">${ICONS.chart}<h2>${escapeHtml(t("chartTitle"))}</h2></span>
      <div class="segmented" role="group">
        <button type="button" class="seg-btn" data-metric="calls" aria-pressed="${chartMetric === "calls"}">${escapeHtml(t("chartCalls"))}</button>
        <button type="button" class="seg-btn" data-metric="tokens" aria-pressed="${chartMetric === "tokens"}">${escapeHtml(t("chartTokens"))}</button>
      </div>
    </div>
    <div class="chart-stage">
      <div class="chart-gridlines" aria-hidden="true"><i></i><i></i><i></i></div>
      <div class="chart-bars">
        ${days
          .map((day, i) => {
            const calls = toFiniteNumber(day.calls) ?? 0;
            const failed = toFiniteNumber(day.failed) ?? 0;
            const tokens = toFiniteNumber(day.tokens) ?? 0;
            const val = chartMetric === "calls" ? calls : tokens;
            const pct = val > 0 ? Math.max(8, Math.round((val / maxVal) * 100)) : 3;
            const labelVal = chartMetric === "calls" ? String(calls) : formatTokens(tokens);
            return `<div class="chart-col ${i === lastIdx ? "is-today" : ""}">
              <div class="chart-tooltip mono tabular">
                <div style="font-weight:650;margin-bottom:2px;">${escapeHtml(day.date)}</div>
                <div>${escapeHtml(t("chartCalls"))}: <b>${calls}</b> · ${escapeHtml(t("filterFailed"))}: <b>${failed}</b></div>
                <div>Tokens: <b>${tokens.toLocaleString()}</b></div>
              </div>
              <span class="chart-val mono tabular">${escapeHtml(labelVal)}</span>
              <div class="chart-bar-wrap"><div class="chart-bar" style="height:${pct}%"></div></div>
              <span class="chart-day mono">${escapeHtml(day.label || day.date.slice(-5))}</span>
            </div>`;
          })
          .join("")}
      </div>
    </div>
  </section>`;
}

// 更新顶部核心粒子球英雄卡片（主活跃任务支持直接中断）
function updateOrbHero(snap: TelemetrySnapshot): void {
  const { active_calls, stats } = snap;
  const primary = active_calls[0];
  const lastHistory = snap.history[0];
  const phase = resolveOrbPhase(
    Boolean(primary),
    primary ? primary.status : lastHistory?.status,
    primary ? primary.steps : lastHistory?.steps,
  );
  const tone = phaseColor(phase);
  activeOrbPhase = phase;
  orbInstance?.setState(phase);

  const heroEl = document.getElementById("orb-hero");
  heroEl?.classList.toggle("fg-live-glow", Boolean(primary));

  const heroSig = JSON.stringify([
    phase,
    primary?.call_id || lastHistory?.call_id || "none",
    primary?.job_id || "",
    primary?.steps?.length || 0,
    primary?.steps?.[primary.steps.length - 1]?.label || "",
    stats.total_calls,
    stats.today_calls,
    stats.avg_duration_ms,
  ]);
  if (domSig.get("orb-hero-content") === heroSig) return;
  domSig.set("orb-hero-content", heroSig);

  const titleEl = document.getElementById("orb-title");
  const chipEl = document.getElementById("orb-phase-chip");
  const pctEl = document.getElementById("orb-pct");
  const subEl = document.getElementById("orb-sub");
  const progEl = document.getElementById("orb-progress");
  const stepsEl = document.getElementById("orb-steps");
  const footEl = document.getElementById("orb-foot");

  if (chipEl) {
    if (primary) {
      chipEl.hidden = false;
      chipEl.textContent = phaseBadgeLabel(phase);
      chipEl.style.color = tone;
      chipEl.style.background = `color-mix(in srgb, ${tone} 12%, transparent)`;
    } else {
      chipEl.hidden = true;
    }
  }

  const totalCalls = toFiniteNumber(stats.total_calls) ?? 0;
  const successCount = toFiniteNumber(stats.success_count) ?? 0;
  const successRate = totalCalls ? Math.round((100 * successCount) / totalCalls) : 100;
  if (primary) {
    const stepCount = primary.steps?.length || 0;
    const elapsed = formatElapsed(primary.elapsed_ms);
    if (titleEl) {
      titleEl.innerHTML = `<span data-orb-clock="${escapeHtml(primary.call_id)}">${escapeHtml(phaseTitle(phase, elapsed))}</span>`;
    }
    const pct = Math.min(92, 16 + stepCount * 14);
    if (pctEl) {
      const pctText = `${primary.model || "codex"} · ${pct}%`;
      pctEl.textContent = pctText;
      pctEl.title = pctText;
    }
    if (subEl) {
      const subText = primary.prompt_preview || primary.progress_note || shortCwd(primary.cwd);
      subEl.textContent = subText;
      subEl.title = subText;
    }

    if (progEl) {
      const tickCount = 14;
      const doneTicks = Math.max(1, Math.round((pct / 100) * tickCount));
      progEl.innerHTML = `<div class="dot-progress">
        <div class="dot-pill shimmer-bar" style="width:${Math.max(18, Math.round(pct * 0.48))}%;background:${tone};opacity:0.94;"></div>
        <div class="dot-ticks">${Array.from(
          { length: tickCount },
          (_, i) => `<span class="dot-tick" style="${i < doneTicks ? `background:${tone};opacity:0.7;` : ""}"></span>`,
        ).join("")}</div>
      </div>`;
    }

    if (stepsEl) {
      const shown = (primary.steps || []).slice(-5);
      stepsEl.innerHTML = shown.length
        ? `<div class="orb-step-list">${shown
            .map((step, i) => {
              const active = i === shown.length - 1;
              return `<div class="orb-step-item ${active ? "is-active" : ""}">
                <span class="orb-step-icon ${active ? "is-pulse" : ""}" style="color:${active ? tone : "var(--fg-ok)"};">${active ? stepKindIcon(step.kind) : ICONS.check}</span>
                <span class="orb-step-label" title="${escapeHtml(step.label)}">${escapeHtml(step.label)}</span>
                <span class="mono subtle orb-step-ts">${escapeHtml(formatClockTime(step.ts))}</span>
              </div>`;
            })
            .join("")}</div>`
        : "";
    }
  } else {
    if (titleEl) titleEl.textContent = phaseTitle(phase, "");
    if (pctEl) {
      const pctText = totalCalls ? `${successRate}%` : "";
      pctEl.textContent = pctText;
      pctEl.title = pctText;
    }
    if (subEl) {
      const subText = lastHistory?.prompt_preview || t("orbIdleSub");
      subEl.textContent = subText;
      subEl.title = subText;
    }
    if (progEl) {
      const tickCount = 14;
      progEl.innerHTML = `<div class="dot-progress">
        <div class="dot-pill" style="width:${totalCalls ? Math.max(14, Math.round(successRate * 0.36)) : 14}%;background:${tone};"></div>
        <div class="dot-ticks">${Array.from({ length: tickCount }, () => '<span class="dot-tick"></span>').join("")}</div>
      </div>`;
    }
    if (stepsEl) stepsEl.innerHTML = "";
  }

  if (footEl) {
    const avgHtml = `<span>${escapeHtml(t("orbDurationFooter", { avg: formatDuration(stats.avg_duration_ms) }))}</span>`;
    const rightHtml = primary?.job_id
      ? `<div class="controls">${avgHtml}<button type="button" class="btn btn-danger" data-cancel="${escapeHtml(primary.job_id)}">${escapeHtml(t("cancel"))}</button></div>`
      : avgHtml;
    footEl.innerHTML = `<span>${escapeHtml(t("orbCallsFooter", { total: totalCalls, today: toFiniteNumber(stats.today_calls) ?? 0 }))}</span>${rightHtml}`;
  }
}

function shouldAdoptQuota(current: QuotaPayload | null, incoming: QuotaPayload | null | undefined): boolean {
  if (!incoming) return false;
  if (!current) return true;
  const incomingTs = toFiniteNumber(incoming.fetched_at);
  const currentTs = toFiniteNumber(current.fetched_at);
  if (incomingTs !== null && currentTs !== null) {
    return incomingTs > currentTs;
  }
  if (incomingTs !== null && currentTs === null) {
    return true;
  }
  if (incomingTs === null && currentTs !== null) {
    return incoming.mode === "api_key";
  }
  return (
    incoming.available !== current.available ||
    incoming.mode !== current.mode ||
    incoming.reason !== current.reason
  );
}

function renderOverview(): void {
  if (!snapshot) return;
  if (shouldAdoptQuota(quotaData, snapshot.quota)) {
    quotaData = snapshot.quota ?? null;
  }
  const { active_calls, stats, defaults } = snapshot;

  setHtmlIfChanged(
    "top-status",
    `status:${active_calls.length}`,
    active_calls.length
      ? `<span class="pill pill-run"><span class="dot dot-pulse"></span>${escapeHtml(t("statusRunning", { n: active_calls.length }))}</span>`
      : `<span class="pill pill-ok"><span class="dot"></span>${escapeHtml(t("statusReady"))}</span>`,
  );

  const now = performance.now();
  activeClocks.clear();
  for (const call of active_calls) {
    activeClocks.set(call.call_id, now - (call.elapsed_ms || 0));
  }

  updateOrbHero(snapshot);

  const extraCalls = active_calls.length > 1 ? active_calls.slice(1) : [];
  setHtmlIfChanged(
    "live-overview",
    JSON.stringify(extraCalls.map((c) => [c.call_id, c.steps?.length || 0])),
    renderLive(extraCalls),
  );

  setHtmlIfChanged("overview-quota", JSON.stringify(quotaData), renderQuotaCard());

  const todayCalls = toFiniteNumber(stats.today_calls) ?? 0;
  const totalCalls = toFiniteNumber(stats.total_calls) ?? 0;
  const successCount = toFiniteNumber(stats.success_count) ?? 0;
  const failedCount = toFiniteNumber(stats.failed_count) ?? 0;
  const cacheHitRateVal = toFiniteNumber(stats.cache_hit_rate) ?? 0;
  const successRate = totalCalls ? Math.round((100 * successCount) / totalCalls) : 0;
  const models = [...stats.by_model].sort((a, b) => (toFiniteNumber(b.calls) ?? 0) - (toFiniteNumber(a.calls) ?? 0));
  const top = models[0];
  const topCalls = toFiniteNumber(top?.calls) ?? 0;
  const topModel = top?.model || defaults.default_model || "—";

  setHtmlIfChanged(
    "overview-kpis",
    JSON.stringify([
      todayCalls,
      totalCalls,
      failedCount,
      stats.total_tokens,
      cacheHitRateVal,
      stats.avg_duration_ms,
      stats.p95_duration_ms,
      topModel,
      topCalls,
    ]),
    `<div class="kpi-grid">
      <article class="fg-shell fg-lift kpi-card">
        <div class="kpi-head"><h2>${escapeHtml(t("kpiCalls"))}</h2><span class="kpi-icon">${ICONS.bolt}</span></div>
        <div class="kpi-value tabular">${todayCalls} <span class="subtle" style="font-size:14px;font-weight:500;">/ ${totalCalls}</span></div>
        <div class="kpi-foot">${escapeHtml(totalCalls ? t("kpiSuccess", { rate: successRate, failed: failedCount }) : t("kpiNoCalls"))}</div>
      </article>
      <article class="fg-shell fg-lift kpi-card">
        <div class="kpi-head"><h2>${escapeHtml(t("kpiTokens"))}</h2><span class="kpi-icon">${ICONS.chip}</span></div>
        <div class="kpi-value tabular">${formatTokens(stats.total_tokens)}</div>
        ${renderTokenVial(stats)}
        <div class="kpi-foot">${escapeHtml(t("kpiCacheHit", { rate: cacheHitRateVal.toFixed(0) }))}</div>
      </article>
      <article class="fg-shell fg-lift kpi-card">
        <div class="kpi-head"><h2>${escapeHtml(t("kpiLatency"))}</h2><span class="kpi-icon">${ICONS.clock}</span></div>
        <div class="kpi-value tabular">${formatDuration(stats.avg_duration_ms)}</div>
        <div class="kpi-foot">${escapeHtml(t("kpiP95", { p95: formatDuration(stats.p95_duration_ms) }))}</div>
      </article>
      <article class="fg-shell fg-lift kpi-card">
        <div class="kpi-head"><h2>${escapeHtml(t("kpiTopModel"))}</h2><span class="kpi-icon">${ICONS.spark}</span></div>
        <div class="kpi-value kpi-model mono">${escapeHtml(topModel)}</div>
        <div class="kpi-foot">${escapeHtml(top ? t("kpiTopCalls", { n: topCalls }) : "—")}</div>
      </article>
    </div>`,
  );

  setHtmlIfChanged(
    "overview-chart",
    JSON.stringify([chartMetric, stats.daily_7d]),
    renderChart(stats.daily_7d || []),
  );

  const maxCalls = Math.max(1, ...models.map((m) => toFiniteNumber(m.calls) ?? 0));
  setHtmlIfChanged(
    "overview-models",
    JSON.stringify(models),
    `<section class="fg-shell section">
      <div class="section-head">
        <span class="section-title">${ICONS.layers}<h2>${escapeHtml(t("modelsShareTitle"))}</h2></span>
        <span class="mono subtle" style="font-size:11.5px;">${escapeHtml(t("modelsCount", { n: models.length }))}</span>
      </div>
      ${
        models.length
          ? models
              .map((m) => {
                const mCalls = toFiniteNumber(m.calls) ?? 0;
                return `
        <div class="model-row">
          <div class="call-head">
            ${renderModelBadge(m.model)}
            <span class="mono tabular muted" style="font-size:11.5px;">${mCalls} · ${formatTokens(m.total_tokens)}</span>
          </div>
          <div class="bar-track"><div class="bar-fill" style="width:${(100 * mCalls) / maxCalls}%"></div></div>
          <div class="controls">${Object.entries(m.efforts)
            .map(([eff, cnt]) => renderEffortPips(eff, cnt))
            .join("")}</div>
        </div>`;
              })
              .join("")
          : `<p class="notice">${escapeHtml(t("noModelUsage"))}</p>`
      }
    </section>`,
  );

  setHtmlIfChanged("overview-health", JSON.stringify(healthData), renderHealthCard(true));
}

function getFilteredHistory(): TelemetryRecord[] {
  if (!snapshot) return [];
  const q = searchQuery.trim().toLowerCase();
  return snapshot.history.filter((rec) => {
    if (modelFilter && rec.model !== modelFilter) return false;
    if (typeFilter === "task" && !rec.tool.includes("task")) return false;
    if (typeFilter === "ask" && rec.tool !== "codex_ask") return false;
    if (typeFilter === "failed" && rec.status === "completed") return false;
    if (typeFilter === "files" && !(rec.changed_files && rec.changed_files.length)) return false;
    if (!q) return true;
    const hay = [
      rec.prompt_preview,
      rec.summary_preview,
      rec.model,
      rec.thread_id || "",
      rec.cwd,
      ...(rec.changed_files || []).map((f) => f.path),
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  });
}

function renderTimeline(): void {
  if (!snapshot) return;
  const select = document.getElementById("history-model") as HTMLSelectElement | null;
  if (select) {
    const models = [...new Set(snapshot.history.map((r) => r.model).filter(Boolean))].sort();
    const currentOpts =
      `<option value="">${escapeHtml(t("allModels"))}</option>` +
      models
        .map((m) => `<option value="${escapeHtml(m)}" ${m === modelFilter ? "selected" : ""}>${escapeHtml(m)}</option>`)
        .join("");
    if (select.innerHTML !== currentOpts) select.innerHTML = currentOpts;
  }

  const filtered = getFilteredHistory();
  const countEl = document.getElementById("history-count");
  if (countEl) countEl.textContent = t("timelineCount", { shown: filtered.length, total: snapshot.history.length });

  const emptyEl = document.getElementById("history-empty");
  if (emptyEl) emptyEl.hidden = filtered.length > 0;

  const listSig = JSON.stringify([
    searchQuery,
    modelFilter,
    typeFilter,
    filtered.map((r) => [r.call_id, r.status, expandedCallIds.has(r.call_id)]),
  ]);
  setHtmlIfChanged(
    "history-list",
    listSig,
    filtered
      .map((rec) => {
        const open = expandedCallIds.has(rec.call_id);
        const ok = rec.status === "completed";
        return `
        <details class="hist-row" data-call-id="${escapeHtml(rec.call_id)}" ${open ? "open" : ""}>
          <summary>
            <div class="call-head">
              <div class="controls">
                <span class="pill ${ok ? "pill-ok" : "pill-err"}"><span class="dot"></span>${escapeHtml(rec.tool)}</span>
                ${renderModelBadge(rec.model)}
                ${renderEffortPips(rec.reasoning_effort)}
              </div>
              <div class="controls mono tabular call-meta">
                <span>${escapeHtml(formatClockTime(rec.timestamp))}</span>
                <span>${formatDuration(rec.duration_ms)}</span>
                ${rec.token_usage ? `<span>${formatTokens(rec.token_usage.total_tokens)}</span>` : ""}
              </div>
            </div>
            ${rec.prompt_preview ? `<p class="muted" style="margin-top:6px;">${escapeHtml(rec.prompt_preview)}</p>` : ""}
          </summary>
          <div class="hist-body">
            ${rec.changed_files?.length ? renderFileChips(rec.changed_files) : ""}
            ${rec.summary_preview ? renderLightMarkdown(rec.summary_preview) : ""}
            ${rec.diff_stat ? renderColorizedDiff(rec.diff_stat) : ""}
            ${rec.error ? `<div class="error">${escapeHtml(rec.error)}</div>` : ""}
            <div class="tokens">${renderTokenBreakdown(rec.token_usage)}</div>
            <div class="controls">
              ${rec.prompt_preview ? `<button type="button" class="btn btn-subtle" data-copy-prompt="${escapeHtml(rec.call_id)}">${ICONS.copy}<span>${escapeHtml(t("copyPrompt"))}</span></button>` : ""}
              ${rec.thread_id ? `<button type="button" class="btn btn-subtle" data-copy-thread="${escapeHtml(rec.thread_id)}">${ICONS.copy}<span>${escapeHtml(t("copyThread"))}</span></button>` : ""}
            </div>
          </div>
        </details>`;
      })
      .join(""),
  );
}

function renderSystem(): void {
  setHtmlIfChanged("system-health", JSON.stringify(healthData), renderHealthCard(false));

  setHtmlIfChanged(
    "local-models",
    JSON.stringify(modelsData),
    !modelsData
      ? `<p class="notice">${escapeHtml(t("loadingModels"))}</p>`
      : !modelsData.models.length
        ? `<p class="notice">${escapeHtml(t("noModels"))}</p>`
        : `<div class="model-grid">${modelsData.models
            .map(
              (m) => `
          <article class="local-model">
            <div class="call-head">
              <h3 class="mono">${escapeHtml(m.id)}</h3>
              <div class="controls">
                ${m.is_configured_default ? `<span class="pill pill-ok">${escapeHtml(t("configuredDefault"))}</span>` : ""}
                ${m.is_cli_default ? `<span class="pill">${escapeHtml(t("cliDefault"))}</span>` : ""}
              </div>
            </div>
            ${m.description ? `<p class="muted">${escapeHtml(m.description)}</p>` : ""}
            <div class="controls">${m.supported_reasoning_efforts.map((e) => renderEffortPips(e)).join("")}</div>
          </article>`,
            )
            .join("")}</div>`,
  );

  const list = threadsData?.threads || [];
  setHtmlIfChanged(
    "thread-list",
    JSON.stringify(list),
    list.length
      ? list
          .map(
            (th) => `
        <article class="thread">
          <div class="call-head">
            <div class="controls">
              <span class="mono" style="font-size:12px;">${escapeHtml(th.thread_id)}</span>
              ${renderModelBadge(th.model)}
              ${renderEffortPips(th.reasoning_effort)}
            </div>
            <div class="controls">
              <span class="muted" style="font-size:11.5px;">${escapeHtml(t("turnsCount", { n: th.turn_count }))}</span>
              <button type="button" class="btn btn-subtle" data-copy-thread="${escapeHtml(th.thread_id)}">${ICONS.copy}<span>${escapeHtml(t("copyThread"))}</span></button>
              <button type="button" class="btn btn-danger" data-close-thread="${escapeHtml(th.thread_id)}">${escapeHtml(t("closeThread"))}</button>
            </div>
          </div>
          <span class="mono subtle" style="font-size:11px;">${escapeHtml(th.cwd)}</span>
        </article>`,
          )
          .join("")
      : `<p class="notice">${escapeHtml(t("noThreads"))}</p>`,
  );
}

function renderAllData(): void {
  renderOverview();
  renderTimeline();
  renderSystem();
}

function setError(message: string): void {
  const el = document.getElementById("telemetry-error");
  if (el) el.textContent = message;
}

// 拉取遥测快照；主动刷新时透传异常以便反馈失败态，后台轮询时记录错误横幅
async function fetchTelemetry(throwOnError = false): Promise<void> {
  try {
    const res = await callToolOrThrow(app, "codex_get_telemetry", { limit: 120 });
    const data = extractStructuredPayload<unknown>(res);
    if (isTelemetrySnapshot(data)) {
      snapshot = data;
      setError("");
      renderOverview();
      renderTimeline();
    } else if (data && typeof data === "object" && (data as { structured_content_truncated?: boolean }).structured_content_truncated) {
      setError("Telemetry snapshot exceeded response budget; keeping last valid state.");
    }
  } catch (err) {
    setError(err instanceof Error ? err.message : String(err));
    if (throwOnError) throw err;
  }
}

// 检测官方协议与二进制健康状态
async function fetchHealth(throwOnError = false): Promise<void> {
  try {
    const res = await callToolOrThrow(app, "codex_app_health", {});
    const data = extractStructuredPayload<HealthPayload>(res);
    if (data) {
      healthData = data;
      setHtmlIfChanged("overview-health", JSON.stringify(healthData), renderHealthCard(true));
      setHtmlIfChanged("system-health", JSON.stringify(healthData), renderHealthCard(false));
    }
  } catch (err) {
    if (throwOnError) throw err;
  }
}

let quotaFetchInFlight = false;
let lastQuotaPollMono = 0;
let quotaReqSeq = 0;
let latestAppliedQuotaSeq = 0;

// 同步 5h 与每周官方额度窗口
async function fetchQuota(force = false, throwOnError = false): Promise<void> {
  if (!force && quotaFetchInFlight) return;
  const reqSeq = ++quotaReqSeq;
  quotaFetchInFlight = true;
  lastQuotaPollMono = performance.now();
  try {
    const res = await callToolOrThrow(app, "codex_app_quota", { force });
    const data = extractStructuredPayload<QuotaPayload>(res);
    if (!data || reqSeq < latestAppliedQuotaSeq) return;
    // 刷新失败（返回 unavailable）时：若已有有效配额则保留旧值不覆盖；主动刷新无论有无旧值均报错提示
    if (data.mode === "unavailable") {
      if (!quotaData?.available) {
        latestAppliedQuotaSeq = reqSeq;
        quotaData = data;
        setHtmlIfChanged("overview-quota", JSON.stringify(quotaData), renderQuotaCard());
      }
      if (throwOnError) throw new Error(data.reason || "Quota refresh failed");
      return;
    }
    const incomingTs = toFiniteNumber(data.fetched_at);
    const currentTs = toFiniteNumber(quotaData?.fetched_at);
    const sameOrNewerForce =
      force && (incomingTs === null || currentTs === null || incomingTs >= currentTs);
    if (shouldAdoptQuota(quotaData, data) || sameOrNewerForce) {
      latestAppliedQuotaSeq = reqSeq;
      quotaData = data;
      setHtmlIfChanged("overview-quota", JSON.stringify(quotaData), renderQuotaCard());
    }
  } catch (err) {
    if (throwOnError) throw err;
  } finally {
    if (reqSeq === quotaReqSeq) quotaFetchInFlight = false;
  }
}

function maybeRefreshStaleQuota(): void {
  if (quotaFetchInFlight) return;
  const nowMono = performance.now();
  if (nowMono - lastQuotaPollMono < 60_000) return;
  const fetchedAt = toFiniteNumber(quotaData?.fetched_at);
  const ageSec = fetchedAt !== null ? Date.now() / 1000 - fetchedAt : Infinity;
  if (
    !quotaData ||
    quotaData.mode === "unavailable" ||
    (quotaData.mode === "chatgpt_official" && ageSec >= 60)
  ) {
    void fetchQuota(false);
  }
}

// 并行加载系统页所需健康检查、本机模型列表与活跃线程
async function fetchSystem(throwOnError = false): Promise<void> {
  systemLoaded = true;
  const modelsReq = callToolOrThrow(app, "codex_app_models", {})
    .then((res) => { modelsData = extractStructuredPayload<ModelListPayload>(res); })
    .catch((err) => { if (throwOnError) throw err; });
  const threadsReq = callToolOrThrow(app, "codex_app_threads", { action: "list" })
    .then((res) => { threadsData = extractStructuredPayload<ThreadListPayload>(res); })
    .catch((err) => { if (throwOnError) throw err; });

  await Promise.all([fetchHealth(throwOnError), modelsReq, threadsReq]);
  renderSystem();
}

function bindInputEvents(): void {
  document.getElementById("history-search")?.addEventListener("input", (e) => {
    searchQuery = (e.target as HTMLInputElement).value;
    renderTimeline();
  });
  document.getElementById("history-model")?.addEventListener("change", (e) => {
    modelFilter = (e.target as HTMLSelectElement).value;
    renderTimeline();
  });
}

root.addEventListener(
  "toggle",
  (event) => {
    const details = event.target as HTMLDetailsElement;
    const callId = details.dataset?.callId;
    if (!callId) return;
    if (details.open) expandedCallIds.add(callId);
    else expandedCallIds.delete(callId);
  },
  true,
);

const busyRefreshIds = new Set<string>();

async function runRefreshAction(
  btnId: string,
  busyLabel: string,
  idleLabel: string,
  targetIds: string[],
  useTopLoader: boolean,
  task: () => Promise<void>,
): Promise<void> {
  if (busyRefreshIds.has(btnId)) return;
  busyRefreshIds.add(btnId);

  const getBtn = () => document.getElementById(btnId) as HTMLButtonElement | null;
  const getTargets = () =>
    targetIds
      .map((id) => {
        const el = document.getElementById(id);
        return (el?.querySelector<HTMLElement>(".fg-shell") || el) as HTMLElement | null;
      })
      .filter((el): el is HTMLElement => Boolean(el));

  const loader = useTopLoader ? document.getElementById("top-loader") : null;
  const startBtn = getBtn();
  if (startBtn) {
    startBtn.disabled = true;
    startBtn.classList.add("is-spinning");
    startBtn.innerHTML = `${ICONS.refresh}<span>${escapeHtml(busyLabel)}</span>`;
  }
  loader?.classList.add("is-active");
  const loadingTargets = getTargets();
  loadingTargets.forEach((el) => el.classList.add("is-reloading"));

  let failed = false;
  try {
    await Promise.all([
      task(),
      new Promise<void>((resolve) => window.setTimeout(resolve, 380)),
    ]);
  } catch {
    failed = true;
  } finally {
    loader?.classList.remove("is-active");
    loadingTargets.forEach((el) => el.classList.remove("is-reloading"));
    getTargets().forEach((el) => el.classList.remove("is-reloading"));
    busyRefreshIds.delete(btnId);
  }

  const endBtn = getBtn();
  if (failed) {
    if (endBtn) {
      endBtn.disabled = false;
      endBtn.classList.remove("is-spinning");
      endBtn.innerHTML = `${ICONS.refresh}<span>${escapeHtml(idleLabel)}</span>`;
    }
    showToast(t("refreshFailed"));
    return;
  }

  pulseReloaded(getTargets());
  if (endBtn) {
    endBtn.disabled = false;
    endBtn.classList.remove("is-spinning");
    endBtn.innerHTML = `<span class="pop-in inline-icon" style="color:var(--fg-ok);">${ICONS.check}</span><span>${escapeHtml(t("updated"))}</span>`;
    window.setTimeout(() => {
      const latestBtn = getBtn();
      if (latestBtn && !busyRefreshIds.has(btnId)) {
        latestBtn.innerHTML = `${ICONS.refresh}<span>${escapeHtml(idleLabel)}</span>`;
      }
    }, 1200);
  }
}

// 沙箱 iframe 无 allow-modals 权限，采用内联二次点击确认替代原生 window.confirm()
async function handleInlineConfirmAction(
  button: HTMLButtonElement,
  confirmKey: string,
  confirmLabel: string,
  onConfirmed: () => Promise<void>,
): Promise<void> {
  const existingTimer = confirmTimers.get(confirmKey);
  if (button.dataset.confirmArmed === "1") {
    if (existingTimer !== undefined) window.clearTimeout(existingTimer);
    confirmTimers.delete(confirmKey);
    delete button.dataset.confirmArmed;
    const prevHtml = button.dataset.idleHtml || button.innerHTML;
    button.classList.remove("is-armed");
    button.innerHTML = prevHtml;
    button.disabled = true;
    try {
      await onConfirmed();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      showToast(t("actionFailed", { msg }), true);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
    return;
  }

  if (existingTimer !== undefined) window.clearTimeout(existingTimer);
  button.dataset.idleHtml = button.innerHTML;
  button.dataset.confirmArmed = "1";
  button.classList.add("is-armed");
  button.textContent = confirmLabel;
  const resetTimer = window.setTimeout(() => {
    confirmTimers.delete(confirmKey);
    if (!button.isConnected) return;
    delete button.dataset.confirmArmed;
    button.classList.remove("is-armed");
    if (button.dataset.idleHtml) button.innerHTML = button.dataset.idleHtml;
  }, 3500);
  confirmTimers.set(confirmKey, resetTimer);
}

// 统一委托仪表盘按钮点击事件（Tab 切换、刷新、二次确认、中断任务、文件跳转）
root.addEventListener("click", async (event) => {
  const button = (event.target as HTMLElement).closest("button");
  if (!button) return;

  if (button.hasAttribute("data-toggle-lang")) {
    toggleLang();
    return;
  }
  if (button.dataset.tab) {
    activeTab = button.dataset.tab as Tab;
    renderShell();
    if (activeTab === "system" && !systemLoaded) void fetchSystem();
    return;
  }
  if (button.dataset.metric) {
    chartMetric = button.dataset.metric as ChartMetric;
    renderOverview();
    return;
  }
  if (button.dataset.filter) {
    typeFilter = button.dataset.filter as TypeFilter;
    root.querySelectorAll<HTMLButtonElement>("[data-filter]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.filter === typeFilter));
    });
    renderTimeline();
    return;
  }
  if (button.id === "auto") {
    autoRefresh = !autoRefresh;
    button.setAttribute("aria-pressed", String(autoRefresh));
    button.textContent = autoRefresh ? t("autoOn") : t("autoOff");
    return;
  }
  if (button.id === "refresh") {
    const targets =
      activeTab === "overview"
        ? ["orb-hero", "overview-quota", "overview-kpis", "overview-chart"]
        : activeTab === "timeline"
          ? ["tab-timeline"]
          : ["tab-system"];
    void runRefreshAction("refresh", t("refreshing"), t("refresh"), targets, true, async () => {
      await Promise.all([
        fetchTelemetry(true),
        fetchQuota(true, true),
        activeTab === "system" ? fetchSystem(true) : Promise.resolve(),
      ]);
    });
    return;
  }
  if (button.id === "refresh-quota") {
    void runRefreshAction("refresh-quota", t("refreshing"), t("quotaRefresh"), ["overview-quota"], false, async () => {
      await fetchQuota(true, true);
    });
    return;
  }
  if (button.id === "refresh-health") {
    void runRefreshAction("refresh-health", t("healthChecking"), t("healthRefresh"), ["tab-system"], false, async () => {
      await fetchHealth(true);
    });
    return;
  }
  if (button.id === "clear") {
    await handleInlineConfirmAction(button, "clear", t("clearConfirmBtn"), async () => {
      const res = await callToolOrThrow(app, "codex_clear_telemetry", {});
      const data = extractStructuredPayload<{ cleared?: boolean; error?: string }>(res);
      if (data && data.cleared === false) {
        throw new Error(data.error || "Failed to clear telemetry history.");
      }
      showToast(t("clearedToast"));
      await fetchTelemetry(false);
    });
    return;
  }
  if (button.id === "export-json") {
    const json = JSON.stringify(getFilteredHistory(), null, 2);
    if (await copyWithFeedback(json, "JSON")) {
      flashCopyButton(button);
      showToast(t("exportedToast"));
    }
    return;
  }
  if (button.id === "reset") {
    await handleInlineConfirmAction(button, "reset", t("resetConfirmBtn"), async () => {
      triggerButtonSpin(button);
      await callToolOrThrow(app, "codex_app_threads", { action: "reset" });
      showToast(t("resetToast"));
      await fetchSystem(false);
    });
    return;
  }
  if (button.dataset.cancel) {
    await handleCancelTaskClick(app, button, button.dataset.cancel, () => fetchTelemetry(false));
    return;
  }
  if (button.dataset.closeThread) {
    button.disabled = true;
    try {
      await callToolOrThrow(app, "codex_app_threads", {
        action: "close",
        thread_id: button.dataset.closeThread,
      });
      showToast(t("closedThreadToast"));
      await fetchSystem(false);
    } catch (err) {
      if (button.isConnected) button.disabled = false;
      const msg = err instanceof Error ? err.message : String(err);
      showToast(t("actionFailed", { msg }), true);
    }
    return;
  }
  if (button.dataset.copyThread) {
    await copyWithFeedback(button.dataset.copyThread, "Thread ID");
    flashCopyButton(button);
    return;
  }
  if (button.dataset.copyPrompt && snapshot) {
    const rec = snapshot.history.find((r) => r.call_id === button.dataset.copyPrompt);
    if (rec?.prompt_preview) {
      await copyWithFeedback(rec.prompt_preview, "Prompt");
      flashCopyButton(button);
    }
    return;
  }
  if (button.dataset.file) {
    const row = button.closest<HTMLElement>("[data-call-id]");
    const rec = snapshot?.history.find((r) => r.call_id === row?.dataset.callId);
    await openFileInAuxPane(app, rec?.cwd || "", button.dataset.file);
  }
});

onLangChange(() => renderShell());

// 250ms 本地单调时钟刷新（纯整数秒，页面不可见时跳过）
window.setInterval(() => {
  if (document.hidden) return;
  const now = performance.now();
  document.querySelectorAll<HTMLElement>("[data-clock]").forEach((clock) => {
    const start = activeClocks.get(clock.dataset.clock!);
    if (start !== undefined) clock.textContent = formatElapsed(now - start);
  });
  document.querySelectorAll<HTMLElement>("[data-orb-clock]").forEach((el) => {
    const start = activeClocks.get(el.dataset.orbClock!);
    if (start !== undefined) {
      el.textContent = phaseTitle(activeOrbPhase, formatElapsed(now - start));
    }
  });
}, 250);

// 3 秒自动轮询刷新，仅在开启自动刷新且页面可见时触发；配额缓存过期时按 60 秒周期同步
window.setInterval(() => {
  if (autoRefresh && !document.hidden) {
    void fetchTelemetry();
    maybeRefreshStaleQuota();
  }
}, 3000);

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && autoRefresh) {
    void fetchTelemetry();
    maybeRefreshStaleQuota();
  }
});

app.ontoolresult = (result) => {
  const data = extractStructuredPayload<unknown>(result);
  if (isTelemetrySnapshot(data)) {
    snapshot = data;
    renderOverview();
    renderTimeline();
  } else {
    void fetchTelemetry();
  }
};

app.onhostcontextchanged = (ctx) => {
  applyThemeFromContext(ctx);
  orbInstance?.redraw();
};

// 先挂载骨架与回调监听再建立 MCP App 握手，随后并行预热初始数据
renderShell();

await app.connect();
applyThemeFromContext(app.getHostContext());
orbInstance?.redraw();
void fetchTelemetry();
void fetchHealth();
void fetchQuota(false);
