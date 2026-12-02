"""支持通过 `python -m codex_mcp` 方式直接启动 MCP 服务。"""

from __future__ import annotations

import sys

from codex_mcp.server import main

if __name__ == "__main__":
    # 将服务主入口的退出码透传给操作系统
    sys.exit(main())
