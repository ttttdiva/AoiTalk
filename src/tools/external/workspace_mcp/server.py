# stdout/stderr リダイレクト — 全importより前に実行すること
import sys

if __name__ == "__main__":
    from src.mcp_logging import configure_logging
    configure_logging("workspace_mcp")

real_stdout = sys.stdout
sys.stdout = sys.stderr

import logging

from dotenv import load_dotenv
from src.runtime_paths import HOME_ROOT

_env_path = HOME_ROOT / ".env"
if _env_path.exists():
    load_dotenv(_env_path)

from mcp.server.fastmcp import FastMCP

logger = logging.getLogger("workspace-mcp")

sys.stdout = real_stdout
sys.stdout.reconfigure(line_buffering=True)

mcp = FastMCP("workspace")

# file_explorer_service をインポート
from src.tools.file_explorer import file_explorer_service

from .tools import file_operations

file_operations.register(mcp, file_explorer_service)

logger.info("Workspace MCP サーバー初期化完了")


def main():
    """MCP サーバーを起動する。"""
    logger.info("Workspace MCP サーバーを起動します...")
    mcp.run()


if __name__ == "__main__":
    main()
