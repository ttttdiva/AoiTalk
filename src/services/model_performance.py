"""Automatic inference performance records for every model run in AoiTalk.

One sample is recorded per completed provider request that reports output
tokens and a measured duration (hooked from TokenTrackingService.record_usage,
the existing usage ledger entry point).  No prompt or response content is
stored: only counts, milliseconds, bytes and closed-vocabulary labels.

Retention (bounded by design, never grows without limit):
* ``aggregates`` keeps exactly one row per (provider, model) with running
  sums/counts, so averages cover all history in O(models) space.
* ``samples`` keeps only the newest ``MAX_SAMPLES_PER_MODEL`` detail rows per
  (provider, model); older rows are deleted on insert after their values have
  already been folded into the aggregate.

Generation speed is decode speed: output_tokens / (duration - TTFT) when a
time-to-first-token is known, otherwise output_tokens / duration.  This
matches how local runtimes report tok/s (prompt evaluation excluded).

VRAM is recorded only for local providers, probed with nvidia-smi right after
the request completes (the model is still resident then).  The value is the
system-wide used VRAM summed over GPUs and is labelled ``vram_scope="system"``
so it is never confused with a per-process figure.  Manual reference
measurements carry their own scope label.

Recording must never break inference: every entry point swallows failures.
Set ``AOITALK_MODEL_PERFORMANCE=0`` to disable, or
``AOITALK_MODEL_PERFORMANCE_DB`` to point the store elsewhere (tests).
"""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MAX_SAMPLES_PER_MODEL = 200
LOCAL_PROVIDERS = frozenset({
    "openai_compatible_local", "ollama", "sglang", "local_llm", "llama_cpp",
    "basalt", "strata",
})
NON_GENERATION_REQUEST_TYPES = frozenset({
    "embedding", "tts", "stt", "image", "audio", "realtime", "speech_rate",
    "search", "vision",
})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sample_key TEXT UNIQUE,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'inference',
    request_type TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER NOT NULL,
    context_tokens INTEGER,
    duration_ms REAL NOT NULL,
    ttft_ms REAL,
    tokens_per_second REAL,
    vram_used_bytes INTEGER,
    vram_scope TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_samples_model ON samples(provider, model, id);
CREATE TABLE IF NOT EXISTS aggregates (
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 0,
    sum_output_tokens INTEGER NOT NULL DEFAULT 0,
    sum_decode_ms REAL NOT NULL DEFAULT 0,
    sum_duration_ms REAL NOT NULL DEFAULT 0,
    sum_ttft_ms REAL NOT NULL DEFAULT 0,
    ttft_count INTEGER NOT NULL DEFAULT 0,
    sum_vram_bytes INTEGER NOT NULL DEFAULT 0,
    vram_count INTEGER NOT NULL DEFAULT 0,
    max_vram_bytes INTEGER,
    first_seen_at TEXT,
    last_seen_at TEXT,
    last_output_tokens INTEGER,
    last_duration_ms REAL,
    last_ttft_ms REAL,
    last_tokens_per_second REAL,
    last_vram_bytes INTEGER,
    last_vram_scope TEXT,
    last_source TEXT,
    PRIMARY KEY (provider, model)
);
"""


def _enabled() -> bool:
    return os.environ.get("AOITALK_MODEL_PERFORMANCE", "1") != "0"


def db_path() -> Path:
    override = os.environ.get("AOITALK_MODEL_PERFORMANCE_DB")
    if override:
        return Path(override)
    from src.services.agent_storage import data_root

    return data_root() / "agents" / "model_performance" / "performance.sqlite3"


def _connect(path: Path, *, write: bool) -> sqlite3.Connection | None:
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=10)
    elif path.exists():
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    else:
        return None
    conn.row_factory = sqlite3.Row
    return conn


def decode_tokens_per_second(output_tokens: int, duration_ms: float,
                             ttft_ms: float | None) -> float | None:
    if output_tokens <= 0 or duration_ms <= 0:
        return None
    decode_ms = duration_ms - ttft_ms if ttft_ms and 0 < ttft_ms < duration_ms else duration_ms
    if decode_ms <= 0:
        return None
    return output_tokens / (decode_ms / 1000.0)


def record_sample(
    *,
    provider: str,
    model: str,
    output_tokens: int,
    duration_ms: float,
    input_tokens: int | None = None,
    context_tokens: int | None = None,
    ttft_ms: float | None = None,
    tokens_per_second: float | None = None,
    vram_used_bytes: int | None = None,
    vram_scope: str | None = None,
    source: str = "inference",
    request_type: str | None = None,
    note: str | None = None,
    sample_key: str | None = None,
    created_at: str | None = None,
    path: Path | None = None,
) -> bool:
    """Store one sample and fold it into the per-model aggregate.

    Returns False (never raises) when the sample is not recordable or the
    store is unavailable, so inference is never affected.
    """
    try:
        provider = str(provider or "").strip()[:100]
        model = str(model or "").strip()[:200]
        output_tokens = int(output_tokens or 0)
        duration_ms = float(duration_ms or 0)
        if not provider or not model or output_tokens <= 0 or duration_ms <= 0:
            return False
        if request_type in NON_GENERATION_REQUEST_TYPES:
            return False
        ttft = float(ttft_ms) if ttft_ms and float(ttft_ms) > 0 else None
        if ttft is not None and ttft >= duration_ms:
            ttft = None
        vram = int(vram_used_bytes) if vram_used_bytes and int(vram_used_bytes) > 0 else None
        scope = (vram_scope or "system") if vram else None
        tps = (float(tokens_per_second) if tokens_per_second
               else decode_tokens_per_second(output_tokens, duration_ms, ttft))
        decode_ms = duration_ms - ttft if ttft else duration_ms
        now = created_at or datetime.now(timezone.utc).isoformat()
        conn = _connect(path or db_path(), write=True)
        assert conn is not None
        try:
            with conn:
                conn.executescript(_SCHEMA)
                if sample_key and conn.execute(
                    "SELECT 1 FROM samples WHERE sample_key = ?", (sample_key,)
                ).fetchone():
                    return False
                conn.execute(
                    """INSERT INTO samples (sample_key, provider, model, source,
                       request_type, input_tokens, output_tokens, context_tokens,
                       duration_ms, ttft_ms, tokens_per_second, vram_used_bytes,
                       vram_scope, note, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (sample_key, provider, model, source, request_type,
                     int(input_tokens) if input_tokens else None, output_tokens,
                     int(context_tokens) if context_tokens else None,
                     duration_ms, ttft, tps, vram, scope, note, now),
                )
                conn.execute(
                    """INSERT INTO aggregates (provider, model, sample_count,
                         sum_output_tokens, sum_decode_ms, sum_duration_ms,
                         sum_ttft_ms, ttft_count, sum_vram_bytes, vram_count,
                         max_vram_bytes, first_seen_at, last_seen_at,
                         last_output_tokens, last_duration_ms, last_ttft_ms,
                         last_tokens_per_second, last_vram_bytes, last_vram_scope,
                         last_source)
                       VALUES (?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(provider, model) DO UPDATE SET
                         sample_count = sample_count + 1,
                         sum_output_tokens = sum_output_tokens + excluded.sum_output_tokens,
                         sum_decode_ms = sum_decode_ms + excluded.sum_decode_ms,
                         sum_duration_ms = sum_duration_ms + excluded.sum_duration_ms,
                         sum_ttft_ms = sum_ttft_ms + excluded.sum_ttft_ms,
                         ttft_count = ttft_count + excluded.ttft_count,
                         sum_vram_bytes = sum_vram_bytes + excluded.sum_vram_bytes,
                         vram_count = vram_count + excluded.vram_count,
                         max_vram_bytes = MAX(COALESCE(max_vram_bytes, 0),
                                              COALESCE(excluded.max_vram_bytes, 0)),
                         last_seen_at = excluded.last_seen_at,
                         last_output_tokens = excluded.last_output_tokens,
                         last_duration_ms = excluded.last_duration_ms,
                         last_ttft_ms = excluded.last_ttft_ms,
                         last_tokens_per_second = excluded.last_tokens_per_second,
                         last_vram_bytes = COALESCE(excluded.last_vram_bytes, last_vram_bytes),
                         last_vram_scope = COALESCE(excluded.last_vram_scope, last_vram_scope),
                         last_source = excluded.last_source""",
                    (provider, model, output_tokens, decode_ms, duration_ms,
                     ttft or 0.0, 1 if ttft else 0, vram or 0, 1 if vram else 0,
                     vram, now, now, output_tokens, duration_ms, ttft, tps,
                     vram, scope, source),
                )
                conn.execute(
                    """DELETE FROM samples WHERE provider = ? AND model = ? AND id NOT IN (
                         SELECT id FROM samples WHERE provider = ? AND model = ?
                         ORDER BY id DESC LIMIT ?)""",
                    (provider, model, provider, model, MAX_SAMPLES_PER_MODEL),
                )
        finally:
            conn.close()
        return True
    except Exception:
        logger.warning("model performance recording failed", exc_info=True)
        return False


def probe_system_vram_used_bytes() -> int | None:
    """System-wide used VRAM (all GPUs) via nvidia-smi; None when unavailable."""
    try:
        completed = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0:
            return None
        total_mib = 0
        for line in completed.stdout.splitlines():
            value = line.strip()
            if value.isdigit():
                total_mib += int(value)
        return total_mib * 1024 * 1024 if total_mib > 0 else None
    except Exception:
        return None


def is_local_provider(provider: str) -> bool:
    return str(provider or "").strip().lower() in LOCAL_PROVIDERS


async def record_from_usage(
    *,
    provider: str,
    model: str,
    output_tokens: int,
    duration_ms: float,
    input_tokens: int | None = None,
    ttft_ms: float | None = None,
    tokens_per_second: float | None = None,
    vram_used_bytes: int | None = None,
    vram_scope: str | None = None,
    request_type: str | None = None,
) -> bool:
    """Record one inference sample; probes VRAM for local providers."""
    if not _enabled():
        return False
    try:
        vram = vram_used_bytes
        scope = vram_scope
        if vram is None and is_local_provider(provider):
            vram = await asyncio.to_thread(probe_system_vram_used_bytes)
            scope = "system" if vram else None
        return await asyncio.to_thread(
            record_sample,
            provider=provider, model=model, output_tokens=output_tokens,
            duration_ms=duration_ms, input_tokens=input_tokens,
            ttft_ms=ttft_ms, tokens_per_second=tokens_per_second,
            vram_used_bytes=vram, vram_scope=scope,
            request_type=request_type,
        )
    except Exception:
        logger.warning("model performance recording failed", exc_info=True)
        return False


_background_tasks: set[asyncio.Task] = set()


def schedule_record_from_usage(**kwargs: Any) -> None:
    """Fire-and-forget recording from the usage ledger; never blocks a turn."""
    if not _enabled():
        return
    try:
        task = asyncio.get_running_loop().create_task(record_from_usage(**kwargs))
    except RuntimeError:
        return
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def summary(path: Path | None = None) -> dict[str, Any]:
    """Per-model latest/average performance for display."""
    models: list[dict[str, Any]] = []
    try:
        conn = _connect(path or db_path(), write=False)
        if conn is not None:
            rows = conn.execute(
                "SELECT * FROM aggregates ORDER BY last_seen_at DESC"
            ).fetchall()
            conn.close()
            for row in rows:
                count = int(row["sample_count"])
                decode_ms = float(row["sum_decode_ms"])
                models.append({
                    "provider": row["provider"],
                    "model": row["model"],
                    "sample_count": count,
                    "latest": {
                        "output_tokens": row["last_output_tokens"],
                        "duration_ms": row["last_duration_ms"],
                        "ttft_ms": row["last_ttft_ms"],
                        "tokens_per_second": row["last_tokens_per_second"],
                        "vram_used_bytes": row["last_vram_bytes"],
                        "vram_scope": row["last_vram_scope"],
                        "source": row["last_source"],
                        "recorded_at": row["last_seen_at"],
                    },
                    "average": {
                        "tokens_per_second": (
                            row["sum_output_tokens"] / (decode_ms / 1000.0)
                            if decode_ms > 0 else None
                        ),
                        "duration_ms": (
                            float(row["sum_duration_ms"]) / count if count else None
                        ),
                        "ttft_ms": (
                            float(row["sum_ttft_ms"]) / row["ttft_count"]
                            if row["ttft_count"] else None
                        ),
                        "vram_used_bytes": (
                            int(row["sum_vram_bytes"]) // row["vram_count"]
                            if row["vram_count"] else None
                        ),
                        "max_vram_used_bytes": row["max_vram_bytes"] or None,
                    },
                    "first_seen_at": row["first_seen_at"],
                    "last_seen_at": row["last_seen_at"],
                })
    except Exception:
        logger.warning("model performance summary failed", exc_info=True)
    return {
        "models": models,
        "retention": {
            "max_samples_per_model": MAX_SAMPLES_PER_MODEL,
            "aggregates": "one row per provider+model, averages cover all history",
        },
    }


def recent_route_decode_speed(provider: str, model: str, *, path: Path | None = None) -> float | None:
    """Median of recent actual inference on this exact transport and wire model."""
    from statistics import median

    conn = None
    try:
        conn = _connect(path or db_path(), write=False)
        if conn is None:
            return None
        rows = conn.execute(
            """SELECT tokens_per_second FROM samples WHERE provider = ? AND model = ?
               AND source = 'inference' AND tokens_per_second > 0
               AND datetime(created_at) >= datetime('now', '-14 days')
               ORDER BY id DESC LIMIT 12""", (provider, model),
        ).fetchall()
        return float(median(row[0] for row in rows)) if rows else None
    except (sqlite3.Error, OSError):
        return None
    finally:
        if conn is not None:
            conn.close()


# One-off reference measurements taken on the owner's RTX 5090 with the same
# prompt, 256 output tokens and a 32K context (speed comparison, not quality).
# Stored as ordinary samples (source="manual_measurement") so they age and
# average exactly like automatic records; seeding is idempotent by sample_key.
_REFERENCE_MEASUREMENTS = (
    {
        "sample_key": "manual:2026-12-19:gsq-rco-q3k:rtx5090:256tok:32k",
        "provider": "openai_compatible_local",
        "model": "GSQ-RCO Q3_K",
        "output_tokens": 256,
        "context_tokens": 32768,
        "duration_ms": 2508.0,
        "ttft_ms": 327.0,
        "tokens_per_second": 116.93,
        "vram_used_bytes": int(17.7 * 1024 ** 3),
        "vram_scope": "system",
        "note": "RTX 5090, same prompt, 256 output tokens, 32K context",
    },
    {
        "sample_key": "manual:2026-12-19:basalt-nvfp4:rtx5090:256tok:32k",
        "provider": "openai_compatible_local",
        "model": "qwen4-35b-a3b-sc117-basalt-nvfp4",
        "output_tokens": 256,
        "context_tokens": 32768,
        "duration_ms": 646.0,
        "ttft_ms": 97.0,
        "tokens_per_second": 465.64,
        "vram_used_bytes": int(22.6 * 1024 ** 3),
        "vram_scope": "system",
        "note": "RTX 5090, same prompt, 256 output tokens, 32K context",
    },
)


def seed_reference_measurements(path: Path | None = None) -> int:
    """Insert the reference measurements once; returns how many were added."""
    added = 0
    for measurement in _REFERENCE_MEASUREMENTS:
        if record_sample(
            source="manual_measurement", request_type="chat", path=path,
            **measurement,
        ):
            added += 1
    return added
