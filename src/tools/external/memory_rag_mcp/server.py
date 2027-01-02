# stdout/stderr リダイレクト — 全importより前に実行すること
import sys

if __name__ == "__main__":
    from src.mcp_logging import configure_logging
    configure_logging("memory_rag_mcp")

real_stdout = sys.stdout
sys.stdout = sys.stderr

import logging

from dotenv import load_dotenv
from src.runtime_paths import HOME_ROOT

_env_path = HOME_ROOT / ".env"
if _env_path.exists():
    load_dotenv(_env_path)

from mcp.server.fastmcp import FastMCP

logger = logging.getLogger("memory-knowledge-mcp")

sys.stdout = real_stdout
sys.stdout.reconfigure(line_buffering=True)

mcp = FastMCP("memory_knowledge")

from .tools import knowledge, memory

memory.register(mcp)
knowledge.register(mcp)

logger.info("Memory/Knowledge MCP サーバー初期化完了")


def main():
    """MCP サーバーを起動する。"""
    logger.info("Memory/Knowledge MCP サーバーを起動します...")
    mcp.run()


if __name__ == "__main__":
    main()
