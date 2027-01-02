"""Startup deadlines and diagnostics for a Caddy process owned by this boot."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from subprocess import Popen
from typing import Sequence

from src.utils.logging_config import FILE_ONLY_LOG_EXTRA
from src.utils.owned_launch import WaitOutcome, wait_for_listener


logger = logging.getLogger(__name__)
CADDY_STALL_ENV = "AOITALK_CADDY_START_STALL_SECONDS"
CADDY_CEILING_ENV = "AOITALK_CADDY_START_CEILING_SECONDS"


def _bounded_seconds(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, ""))
    except ValueError:
        return default
    return value if 5.0 <= value <= 7200.0 else default


def caddy_wait_limits() -> tuple[float, float]:
    """Bound both a hung listener and a process still producing output."""
    stall = _bounded_seconds(CADDY_STALL_ENV, 30.0)
    return stall, max(stall, _bounded_seconds(CADDY_CEILING_ENV, 120.0))


def wait_for_launched_listener(
    proc: Popen, port: int, *, log_paths: Sequence[Path] = ()
) -> WaitOutcome:
    stall, ceiling = caddy_wait_limits()

    def heartbeat(elapsed: float, idle: float) -> None:
        logger.info(
            "Caddy is still starting: waited=%.0fs idle=%.0fs port=%s launcher_pid=%s",
            elapsed,
            idle,
            port,
            proc.pid,
            extra=FILE_ONLY_LOG_EXTRA,
        )

    outcome = wait_for_listener(
        proc,
        "127.0.0.1",
        port,
        stall_seconds=stall,
        ceiling_seconds=ceiling,
        log_paths=tuple(log_paths),
        on_wait=heartbeat,
        heartbeat_seconds=30.0,
    )
    if not outcome.ready:
        logger.error(
            "Caddy did not start listening on %s: reason=%s %s",
            port,
            outcome.reason,
            outcome.describe(),
            extra=FILE_ONLY_LOG_EXTRA,
        )
    elif outcome.waited_seconds >= 15:
        logger.info(
            "Caddy listening on %s after %.0fs",
            port,
            outcome.waited_seconds,
            extra=FILE_ONLY_LOG_EXTRA,
        )
    return outcome
