"""停止している 73 Generation Studio を起動する（Windows の loopback 構成だけ）。

73 は自分の launcher（``run.bat``）で起動する。41 はそれを非対話・非表示で呼び、
API の受け口が開くまで待つだけで、73 の構成・秘密値・プロセスは管理しない。
起動したプロセスは backend の Job Object と親子関係の外に置くため、41 の再起動で
73 は止まらない。
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from src.runtime_paths import HOME_ROOT

logger = logging.getLogger(__name__)

# 73 の run.bat。未設定なら隣接する 73 を使い、``off`` で自動起動しない。
LAUNCHER_ENV = "AOITALK_SCENE_IMAGE_STUDIO_LAUNCHER"

_DEFAULT_LAUNCHER = HOME_ROOT.parent / "73_ComfyUI-Workbench" / "run.bat"
_LOG_PATH = HOME_ROOT / "logs" / "scene_image_studio" / "launcher.log"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# 初回は Rust の release build を含むため長めに待つ。この間は二重に起動しない。
_START_TIMEOUT_SECONDS = 900.0
_POLL_SECONDS = 5.0
# 73 の launcher へ 41 の設定と秘密値を持ち込まない（73 は自分の .env を読む）。
_DROPPED_PREFIXES = ("GENERATION_STUDIO_", "AOITALK_", "PG", "POSTGRES", "PYTHON", "VIRTUAL_ENV", "__PYVENV")
_DROPPED_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "DATABASE_URL")
# 中継の Python はすぐ終了し、launcher と backend の親子関係を切る。
_DETACH = (
    "import subprocess,sys\n"
    "with open(sys.argv[1],'wb') as log:\n"
    "    subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,stdout=log,stderr=log,"
    "creationflags=0x08000000|0x00000200,close_fds=True)\n"
)

_launched_at: float | None = None


def launcher_path(origin: str) -> Path | None:
    """自動起動できる場合の launcher。"""
    if os.name != "nt" or urlsplit(origin).hostname not in _LOOPBACK_HOSTS:
        return None
    raw = (os.getenv(LAUNCHER_ENV) or "").strip()
    if raw.lower() == "off":
        return None
    path = Path(raw) if raw else _DEFAULT_LAUNCHER
    return path if path.is_file() else None


def _launch_environment() -> dict[str, str]:
    return {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(_DROPPED_PREFIXES)
        and not name.upper().endswith(_DROPPED_SUFFIXES)
    }


def _spawn(launcher: Path) -> None:
    _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    python = getattr(sys, "_base_executable", "") or sys.executable
    subprocess.run(
        [
            python, "-I", "-c", _DETACH, str(_LOG_PATH),
            "cmd.exe", "/d", "/c", str(launcher), "-NonInteractive", "-NoBrowser",
        ],
        cwd=str(launcher.parent),
        env=_launch_environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        # backend の Job Object から外す。拒否された場合は起動しない。
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB,
        timeout=60,
        check=True,
    )


async def _port_open(origin: str) -> bool:
    parts = urlsplit(origin)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(parts.hostname, port), timeout=3.0
        )
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


async def ensure_studio_running(origin: str) -> bool:
    """73 の受け口が開いていなければ起動し、開くまで待つ。開けば True。"""
    global _launched_at

    launcher = launcher_path(origin)
    if launcher is None:
        return False
    if await _port_open(origin):
        return True
    now = time.monotonic()
    if _launched_at is None or now - _launched_at >= _START_TIMEOUT_SECONDS:
        _launched_at = now
        logger.info("73 が停止しているため起動します (log=%s)", _LOG_PATH)
        try:
            _spawn(launcher)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("73 を起動できませんでした: %s", type(exc).__name__)
            return False
    deadline = _launched_at + _START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        await asyncio.sleep(_POLL_SECONDS)
        if await _port_open(origin):
            logger.info("73 の起動を確認しました")
            return True
    logger.warning("73 が起動待ちの時間内に応答しませんでした (log=%s)", _LOG_PATH)
    return False
