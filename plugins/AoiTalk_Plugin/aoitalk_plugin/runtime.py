"""Shared entry-point initialization for the standalone AoiTalk MCP process."""
from __future__ import annotations

import logging
import os
from pathlib import Path
from logging.handlers import RotatingFileHandler
import re
import stat
import time
from threading import Lock
from .paths import PACKAGE_ROOT, REPOSITORY_ROOT


LOG_ROOT = REPOSITORY_ROOT / "logs" / "aoitalk_plugin"
_INITIALIZE_LOCK = Lock()
_INITIALIZED = False
_CLIENT_NAMES = {"muse": "Muse", "claude": "Claude"}
_CLIENT_NAME = "外部のAI"


def client_name() -> str:
    """The AI on the other end of this process, as AoiTalk shows it to the owner."""
    return _CLIENT_NAME

_SECRET_ENV_NAMES = (
    "CONTROL_PLANE_API_KEY",
    "OPENAI_ADMIN_KEY",
    "OPENAI_ADMIN_API_KEY",
    "OPENAI_API_KEY",
    "HOME_MCP_AOITALK_RUNTIME_API_KEY",
    "AOITALK_PLUGIN_RUNTIME_API_KEY",
    "TUNNEL_RUNTIME_API_KEY",
)


def prepare_runtime(*, service: str = "stdio") -> None:
    """Reject scoped gateway children, scrub secrets, and route diagnostics."""
    global _INITIALIZED, _CLIENT_NAME
    with _INITIALIZE_LOCK:
        if _INITIALIZED:
            return
        if os.environ.get("HOME_MCP_PROFILE"):
            raise RuntimeError("HOME_MCP_PROFILE cannot be used with the AoiTalk plugin entry")

        _CLIENT_NAME = _CLIENT_NAMES.get(service, _CLIENT_NAME)
        for name in _SECRET_ENV_NAMES:
            os.environ.pop(name, None)

        log_root = Path(os.environ.get("AOITALK_PLUGIN_LOG_ROOT", str(LOG_ROOT))).expanduser()
        tool_logs = log_root / "tool_logs"
        tool_logs.mkdir(parents=True, exist_ok=True)
        log_root.mkdir(parents=True, exist_ok=True)
        os.environ["HOME_MCP_TOOL_LOG_DIR"] = str(tool_logs)

        # 同時接続する stdio と HTTP が Windows でログを取り合わないよう分離。
        cutoff = time.time() - 7 * 86400
        for old in log_root.glob(f"runtime-{service}-*.log*"):
            if not re.fullmatch(rf"runtime-{re.escape(service)}-[0-9]+(?:\.raw)?\.log(?:\.[1-3])?", old.name):
                continue
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass
        path = log_root / f"runtime-{service}-{os.getpid()}.log"
        http = service in {"muse", "claude"}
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
        logfile = RotatingFileHandler(
            path,
            maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8", errors="backslashreplace",
        )
        logging.basicConfig(level=logging.INFO, handlers=[logfile], force=True,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        logging.captureWarnings(True)
        logging.raiseExceptions = False
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            logger = logging.getLogger(name)
            logger.handlers.clear()
            logger.propagate = True
        # httpx INFO request lines include signed attachment URLs; never log them.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        _INITIALIZED = True
