# stdout/stderr リダイレクト — 全importより前に実行すること
# STDIO MCPサーバーでは stdout が JSON-RPC 通信に使用されるため、
# ライブラリの print 出力が混入しないようにする
import os
import sys

if __name__ == "__main__":
    from src.mcp_logging import configure_logging
    configure_logging("utility_mcp")

real_stdout = sys.stdout
sys.stdout = sys.stderr

# --- ここから安全にインポート可能 ---
import logging

from dotenv import load_dotenv
from src.runtime_paths import HOME_ROOT

# プロジェクトルートの .env を読み込む
_env_path = HOME_ROOT / ".env"
if _env_path.exists():
    load_dotenv(_env_path)

from mcp.server.fastmcp import FastMCP

logger = logging.getLogger("utility-mcp")

# stdout を MCP プロトコル用に復元
sys.stdout = real_stdout
sys.stdout.reconfigure(line_buffering=True)

# FastMCP サーバーインスタンス
mcp = FastMCP("utility")

# 環境変数
openweather_api_key = os.getenv("OPENWEATHER_API_KEY", "")

# ツール登録
from .tools import time_tools, calculation, weather

time_tools.register(mcp)
calculation.register(mcp)
weather.register(mcp, openweather_api_key)

logger.info("Utility MCP サーバー初期化完了")


def main():
    """MCP サーバーを起動する。"""
    logger.info("Utility MCP サーバーを起動します...")
    mcp.run()


if __name__ == "__main__":
    main()
