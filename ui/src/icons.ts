/**
 * 零外部依赖的 1.5px 描边线性 SVG 图标集（沿用 Linear / Raycast 极简风格）。
 */

// 面板与卡片使用的内联 SVG 图标字典
export const ICONS = {
  codexMark: `<svg class="brand-logo" viewBox="0 0 24 24" fill="none" aria-hidden="true">
    <rect x="2.5" y="2.5" width="19" height="19" rx="6" fill="currentColor" fill-opacity="0.1" stroke="currentColor" stroke-opacity="0.32" stroke-width="1.35"/>
    <path d="M8.5 9.2 11.8 12l-3.3 2.8M12.8 14.8h3.2" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  shield: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M8 1.6 13 3.7v3.8c0 3.2-2.1 5.6-5 6.9-2.9-1.3-5-3.7-5-6.9V3.7L8 1.6Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>
    <path d="m5.8 8.1 1.5 1.5 3-3.1" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  spark: `<svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M8 1.8 9.6 6.4 14.2 8 9.6 9.6 8 14.2 6.4 9.6 1.8 8l4.6-1.6L8 1.8Z" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"/>
  </svg>`,
  file: `<svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M4 2.2h5.2L12.5 5.5V13.8H4V2.2Z" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"/>
    <path d="M9 2.4v3.3h3.3" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"/>
  </svg>`,
  terminal: `<svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <rect x="1.8" y="2.6" width="12.4" height="10.8" rx="2.4" stroke="currentColor" stroke-width="1.45"/>
    <path d="m4.8 6.4 2 1.7-2 1.7m3.3.1h3" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  search: `<svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <circle cx="7.2" cy="7.2" r="4.5" stroke="currentColor" stroke-width="1.45"/>
    <path d="m10.7 10.7 3 3" stroke="currentColor" stroke-width="1.45" stroke-linecap="round"/>
  </svg>`,
  message: `<svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M3 3.2h10a1.5 1.5 0 0 1 1.5 1.5v6A1.5 1.5 0 0 1 13 12.2H6.6L3.4 14v-1.8H3a1.5 1.5 0 0 1-1.5-1.5v-6A1.5 1.5 0 0 1 3 3.2Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>
  </svg>`,
  check: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="m3.4 8.4 3 3 6.2-6.4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  refresh: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M13.2 8a5.2 5.2 0 1 1-1.3-3.4M13.2 2.4v2.8h-2.8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  copy: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <rect x="5.4" y="5.4" width="8" height="8" rx="1.8" stroke="currentColor" stroke-width="1.45"/>
    <path d="M10.6 5.4V3.8A1.4 1.4 0 0 0 9.2 2.4H3.8a1.4 1.4 0 0 0-1.4 1.4v5.4a1.4 1.4 0 0 0 1.4 1.4h1.6" stroke="currentColor" stroke-width="1.45"/>
  </svg>`,
  bolt: `<svg class="icon-md" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M9 1.8 3.6 8.8h4.2L7 14.2l5.4-7H8.2L9 1.8Z" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"/>
  </svg>`,
  chip: `<svg class="icon-md" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <rect x="4.2" y="4.2" width="7.6" height="7.6" rx="1.6" stroke="currentColor" stroke-width="1.45"/>
    <path d="M6.4 1.8v2.2m3.2-2.2v2.2M6.4 12v2.2m3.2-2.2v2.2M1.8 6.4H4m-2.2 3.2H4m8-3.2h2.2M12 9.6h2.2" stroke="currentColor" stroke-width="1.35" stroke-linecap="round"/>
  </svg>`,
  clock: `<svg class="icon-md" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <circle cx="8" cy="8" r="5.8" stroke="currentColor" stroke-width="1.45"/>
    <path d="M8 4.8V8l2.2 1.5" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  gauge: `<svg class="icon-md" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M2.6 11.4a6 6 0 1 1 10.8 0" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
    <path d="m8 9.2 2.8-3.2" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
  </svg>`,
  chart: `<svg class="icon-md" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M3 13V8.2m3.3 4.8V5.2m3.4 7.8V7.2M13 13V3.2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>
  </svg>`,
  globe: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <circle cx="8" cy="8" r="5.8" stroke="currentColor" stroke-width="1.4"/>
    <path d="M2.4 8h11.2M8 2.2c1.6 1.7 2.4 3.7 2.4 5.8S9.6 12.1 8 13.8C6.4 12.1 5.6 10.1 5.6 8S6.4 3.9 8 2.2Z" stroke="currentColor" stroke-width="1.3"/>
  </svg>`,
  trash: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M3 4.4h10M6.2 4.4V3h3.6v1.4m-5.4 0 .6 8.4a1.2 1.2 0 0 0 1.2 1.1h3.6a1.2 1.2 0 0 0 1.2-1.1l.6-8.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  download: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M8 2.6v7.4m0 0-2.6-2.6M8 10l2.6-2.6M2.8 12.6h10.4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  overview: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <rect x="2.2" y="2.2" width="4.8" height="4.8" rx="1.2" stroke="currentColor" stroke-width="1.4"/>
    <rect x="9" y="2.2" width="4.8" height="4.8" rx="1.2" stroke="currentColor" stroke-width="1.4"/>
    <rect x="2.2" y="9" width="4.8" height="4.8" rx="1.2" stroke="currentColor" stroke-width="1.4"/>
    <rect x="9" y="9" width="4.8" height="4.8" rx="1.2" stroke="currentColor" stroke-width="1.4"/>
  </svg>`,
  history: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M3.2 8a4.8 4.8 0 1 0 1.2-3.2M3.2 2.8v2.6h2.6M8 5.2V8l2 1.2" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
  sliders: `<svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M2.4 4.5h11.2M2.4 8h11.2M2.4 11.5h11.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>
    <circle cx="5.5" cy="4.5" r="1.4" fill="var(--fg-surface)" stroke="currentColor" stroke-width="1.4"/>
    <circle cx="10.5" cy="8" r="1.4" fill="var(--fg-surface)" stroke="currentColor" stroke-width="1.4"/>
    <circle cx="6.5" cy="11.5" r="1.4" fill="var(--fg-surface)" stroke="currentColor" stroke-width="1.4"/>
  </svg>`,
  layers: `<svg class="icon-md" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M8 2.4 13.6 5.6 8 8.8 2.4 5.6 8 2.4Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>
    <path d="M2.4 8.2 8 11.4l5.6-3.2M2.4 10.8 8 14l5.6-3.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`,
} as const;

// 根据 Codex 执行步骤类型映射对应语义图标
export function stepKindIcon(kind?: string): string {
  switch (kind) {
    case "fileChange":
      return ICONS.file;
    case "commandExecution":
      return ICONS.terminal;
    case "webSearch":
      return ICONS.search;
    case "agentMessage":
      return ICONS.message;
    case "reasoning":
    case "plan":
    default:
      return ICONS.spark;
  }
}
