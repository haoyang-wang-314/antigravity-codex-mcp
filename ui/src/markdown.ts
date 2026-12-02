import { escapeHtml } from "./shared.js";

// 对单行文本做 HTML 转义后渲染行内代码与加粗标记，防止 XSS 注入
function renderInline(raw: string): string {
  let html = escapeHtml(raw);
  html = html.replace(/`([^`]+)`/g, '<code class="md-code">$1</code>');
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  return html;
}

// 轻量级 Markdown 渲染器：支持围栏代码块、标题、列表与段落
export function renderLightMarkdown(source: string): string {
  const text = (source || "").replace(/\r\n/g, "\n").trim();
  if (!text) return "";

  // 按三反引号交替切分正文段与代码块段
  const blocks = text.split(/```/);
  const parts: string[] = [];

  blocks.forEach((segment, idx) => {
    if (idx % 2 === 1) {
      const nl = segment.indexOf("\n");
      const code = nl >= 0 ? segment.slice(nl + 1) : segment;
      parts.push(`<pre class="detail-pre">${escapeHtml(code.trimEnd())}</pre>`);
      return;
    }

    const lines = segment.split("\n");
    let listBuffer: string[] = [];
    let paraBuffer: string[] = [];

    const flushPara = () => {
      if (!paraBuffer.length) return;
      parts.push(`<p>${paraBuffer.map(renderInline).join("<br/>")}</p>`);
      paraBuffer = [];
    };
    const flushList = () => {
      if (!listBuffer.length) return;
      parts.push(`<ul>${listBuffer.map((item) => `<li>${renderInline(item)}</li>`).join("")}</ul>`);
      listBuffer = [];
    };

    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) {
        flushPara();
        flushList();
        continue;
      }
      const heading = line.match(/^#{1,3}\s+(.+)$/);
      if (heading) {
        flushPara();
        flushList();
        parts.push(`<div class="md-h">${renderInline(heading[1])}</div>`);
        continue;
      }
      const bullet = line.match(/^(?:[-*+]|\d+\.)\s+(.+)$/);
      if (bullet) {
        flushPara();
        listBuffer.push(bullet[1]);
        continue;
      }
      flushList();
      paraBuffer.push(line);
    }
    flushPara();
    flushList();
  });

  return `<div class="md-body">${parts.join("")}</div>`;
}
