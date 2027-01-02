"""Read-only model performance summary for the settings Models tab.

Samples are recorded automatically from the usage ledger (see
src/services/model_performance.py); this route only projects the bounded
per-model aggregates.  The reference measurements are seeded as ordinary
samples on first read so they appear next to automatic records.
"""
from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel

from src.api.operations import Depends
from starlette.requests import Request

from ...services import model_performance


class PerformanceLatest(BaseModel):
    output_tokens: int | None = None
    duration_ms: float | None = None
    ttft_ms: float | None = None
    tokens_per_second: float | None = None
    vram_used_bytes: int | None = None
    vram_scope: str | None = None
    source: str | None = None
    recorded_at: str | None = None


class PerformanceAverage(BaseModel):
    tokens_per_second: float | None = None
    duration_ms: float | None = None
    ttft_ms: float | None = None
    vram_used_bytes: int | None = None
    max_vram_used_bytes: int | None = None


class ModelPerformanceEntry(BaseModel):
    provider: str
    model: str
    sample_count: int
    latest: PerformanceLatest
    average: PerformanceAverage
    first_seen_at: str | None = None
    last_seen_at: str | None = None


class ModelPerformanceSummary(BaseModel):
    models: list[ModelPerformanceEntry]
    retention: dict[str, Any]


def register_model_performance_routes(app, server, require_auth):
    @app.get("/api/model-performance", response_model=ModelPerformanceSummary,
             operation_id="model_performance_summary")
    async def performance_summary(request: Request,
                                  _: None = Depends(require_auth)):
        def _load() -> dict[str, Any]:
            model_performance.seed_reference_measurements()
            return model_performance.summary()

        return await asyncio.to_thread(_load)
