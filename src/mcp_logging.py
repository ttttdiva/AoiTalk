"""専用 MCP プロセスの診断出力。stdout はプロトコル専用。"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import stat
import time

from src.runtime_paths import HOME_ROOT


def configure_logging(service: str, root: Path | None = None, *, http: bool = False) -> None:
    if root is None:
        root = HOME_ROOT / "logs" / "mcp"
    root.mkdir(parents=True, exist_ok=True)
    # Windows で複数のサーバーが同じファイルをローテーションしないよう分離。
    cutoff = time.time() - 7 * 86400
    for old in root.glob(f"{service}-*.log*"):
        if not re.fullmatch(rf"{re.escape(service)}-[0-9]+(?:\.raw)?\.log(?:\.[1-3])?", old.name):
            continue
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass  # 他のプロセスが使用中のログは残す。
    path = root / f"{service}-{os.getpid()}.log"
    # SDK 外の警告やネイティブ拡張の出力も、未読のパイプに戻さない。
    # stdio の fd 1 は MCP 通信用のまま維持する。
    for fd in ((2, 1) if http else (2,)):
        try:
            piped = stat.S_ISFIFO(os.fstat(fd).st_mode)
        except OSError:
            continue
        if piped:
            with path.with_suffix(".raw.log").open("ab") as raw:
                os.dup2(raw.fileno(), fd, inheritable=False)
    handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=3,
                                  encoding="utf-8", errors="backslashreplace")
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.captureWarnings(True)
    logging.raiseExceptions = False  # ログ書き込み失敗を stderr に再送しない。
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
