"""Shared ClipIngest v5 value objects and errors."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID


class ClipIngestError(RuntimeError):
    """Docsを変更する前に利用者へ返せるクリップ取り込みの停止理由。"""


class ClipIngestNeedsReviewError(ClipIngestError):
    """分類や文章生成が確定できず、Docsへ保存せず受付台帳の要確認に保留すべき理由。"""

    def __init__(self, message: str, *, review_reason: str = "docs_needs_review") -> None:
        super().__init__(message)
        self.review_reason = review_reason


@dataclass
class ClipTarget:
    """A configured or explicit container. Only scalars cross session boundaries."""

    node_id: UUID
    docs_library_id: UUID
    label: str
    breadcrumb: list[str] = field(default_factory=list)
    routing_hint: str = ""
    fallback: bool = False
    explicit: bool = False


@dataclass
class ClipIngestResult:
    target_id: str
    target_label: str
    action: str
    changed_node_id: str | None
    changed_node_title: str | None
    open_node_id: str
    open_node_title: str
    direct_urls: list[str]
    supplemental_urls: list[str]
    failed_urls: list[dict[str, str]]
    used_urls: list[str]
    unconfirmed: list[str]
    attachments: list[dict[str, Any]] = field(default_factory=list)
    supertag: str | None = None
    model_tier: str = "none"
    decision_engine: str = "none"
    preview_used: bool = False
    clip_ingest_receipt_id: str | None = None
    index_pending: bool = False
