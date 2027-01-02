# stdout/stderr リダイレクト — 全importより前に実行すること
# MCP プロトコルは stdout で JSON-RPC を使用するため、ライブラリ出力は stderr へ
import sys

if __name__ == "__main__":
    from src.mcp_logging import configure_logging
    configure_logging("x_search_mcp")

real_stdout = sys.stdout
sys.stdout = sys.stderr

import logging

from dotenv import load_dotenv
from src.runtime_paths import HOME_ROOT

_env_path = HOME_ROOT / ".env"
if _env_path.exists():
    load_dotenv(_env_path, override=True)

from mcp.server.fastmcp import FastMCP

logger = logging.getLogger("x-search-mcp")

# stdout を復元（MCP JSON-RPC 通信用）
sys.stdout = real_stdout
sys.stdout.reconfigure(line_buffering=True)

# FastMCP サーバーインスタンス
mcp = FastMCP("x_search")

# 共有 API クライアント
from .api_client import XSearchAPIClient

api_client = XSearchAPIClient()

# ツール登録
from .tools import search, analysis

search.register(mcp, api_client)
analysis.register(mcp, api_client)

logger.info("X Search MCP サーバー初期化完了")


def main():
    """MCP サーバーを起動する。"""
    logger.info("X Search MCP サーバーを起動します...")
    mcp.run()


if __name__ == "__main__":
    main()
