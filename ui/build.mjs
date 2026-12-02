import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
// 将单文件 HTML 产物输出到 Python 包内的 ui_dist 目录，供 MCP resources/read 直接读取
const distDir = path.resolve(__dirname, "..", "src", "codex_mcp", "ui_dist");
fs.mkdirSync(distDir, { recursive: true });

// 将 TypeScript 入口打包为零外链的自包含单文件 HTML，并注入严格 CSP
async function buildSingleHtml(entryFile, title, outFile) {
  const res = await esbuild.build({
    entryPoints: [path.join(__dirname, "src", entryFile)],
    bundle: true,
    format: "esm",
    minify: true,
    write: false,
    target: ["es2022"],
  });

  // 转义内联脚本中的闭合标签，避免提前截断外层 <script type="module">
  const jsCode = res.outputFiles[0].text.replaceAll("</script>", "<\\/script>");
  const html = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:;">
<title>${title}</title>
</head>
<body>
<div id="app"></div>
<script type="module">
${jsCode}
</script>
</body>
</html>
`;
  const target = path.join(distDir, outFile);
  fs.writeFileSync(target, html, "utf-8");
  console.log(`Built ${outFile} (${Buffer.byteLength(html, "utf-8")} bytes)`);
}

// 分别构建侧栏状态面板与全局监控仪表盘
await buildSingleHtml("sidebar.ts", "Codex Status", "sidebar.html");
await buildSingleHtml("dashboard.ts", "Codex Monitor", "dashboard.html");
