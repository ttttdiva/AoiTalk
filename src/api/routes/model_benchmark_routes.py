"""Read-only, administrator-scoped model benchmark evidence."""
from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from src.api.operations import Depends, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel

from ...app_config_store import RETIRED_LEDGER_IDS
from ...jobs import model_benchmarks
from ...jobs.model_catalog import RETIRED_ROUTES
from ...jobs.model_ledger import DEFAULT_BY_ID


class BenchmarkTierResult(BaseModel):
    passed: int
    total: int


class BenchmarkRunSummary(BaseModel):
    id: str
    ledger_id: str
    use: str
    route: dict[str, str]
    model_revision: str | None = None
    baseline: int | None = None
    anchor: bool
    suite_id: str
    version: str
    suite_hash: str
    coverage_hash: str
    created_at: str
    status: str
    source: str | None = None
    reason: str | None = None
    finished_at: str | None = None
    raw_score: float | None = None
    passed: int | None = None
    total: int
    tiers: dict[str, BenchmarkTierResult]
    comparable: bool


class BenchmarkCalibration(BaseModel):
    state: str
    score: int | None = None
    range: list[int] | None = None
    anchor_count: int


class BenchmarkCheck(BaseModel):
    label: str
    expected: Any = None
    actual: Any = None
    passed: bool
    reason: str | None = None


class BenchmarkCaseResult(BaseModel):
    id: str
    title: str
    tier: str
    prompt: str
    answer: Any = None
    passed: bool
    checks: list[BenchmarkCheck]


class BenchmarkGrade(BaseModel):
    raw_score: float | None = None
    passed: int
    total: int
    tiers: dict[str, BenchmarkTierResult]
    cases: list[BenchmarkCaseResult]
    format_error: str | None = None
    unexpected_ids: list[str]


class BenchmarkRunDetail(BenchmarkRunSummary):
    description: str
    prompt: str
    evidence: dict[str, Any]
    output: str
    result: BenchmarkGrade | None = None
    receipt_hash: str | None = None
    calibration: BenchmarkCalibration
    peers: list[BenchmarkRunSummary]


class BenchmarkHistory(BaseModel):
    ledger_id: str
    supported_uses: list[str]
    runs: list[BenchmarkRunSummary]
    has_more: bool
    offset: int
    detail: BenchmarkRunDetail | None = None


def register_model_benchmark_routes(app, server, require_auth):
    @app.get("/api/model-benchmarks/{ledger_id}", response_model=BenchmarkHistory,
             operation_id="model_benchmark_history")
    async def history(request: Request, ledger_id: str, run_id: UUID | None = None,
                      offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=30),
                      _: None = Depends(require_auth)):
        if not await server._is_admin_user(request):
            raise HTTPException(403, "Administrator privileges required")
        # Archived evidence remains readable, without adding the route back to selection.
        if ledger_id not in DEFAULT_BY_ID and ledger_id not in RETIRED_ROUTES and ledger_id not in RETIRED_LEDGER_IDS:
            raise HTTPException(404, "Unknown model ledger entry")
        try:
            return await asyncio.to_thread(model_benchmarks.history_view, ledger_id,
                                           run_id=str(run_id) if run_id else None,
                                           offset=offset, limit=limit)
        except LookupError:
            raise HTTPException(404, "Benchmark run not found") from None

