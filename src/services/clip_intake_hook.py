"""ClipIngestの前段へ追加の振り分けを差し込むための汎用フック。

何も登録されていなければ、ClipIngestは従来どおりすべてをDocsへ取り込む。
登録するかどうかはサーバー起動時の構成が決める。
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import Any, ContextManager, Protocol


@dataclass
class ClipDispatch:
    """前段の処理結果。``result`` がある場合、後段の取り込みは行わない。"""

    source: str = ""
    upload_ids: list[str] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] | None = None
    context: Any = None
    # 展開済み本文のリンクを再取得しないため、外部取得に使う原文を別に渡せる。
    fetch_source: str | None = None
    original_source: str | None = None
    prepare_post: Any = None


class ClipIntakeHandler(Protocol):
    def scope(self) -> ContextManager[Any]:
        """取り込み全体を包む実行コンテキスト。"""

    async def dispatch(
        self,
        *,
        user_id: Any,
        source: str,
        upload_ids: list[str],
        attachments: list[dict[str, Any]],
        storage: Any,
        force_docs: bool = False,
        is_retry: bool = False,
        skip_image_recognition: bool = False,
        job_id: Any = None,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> ClipDispatch: ...

    async def complete(self, user_id: Any, dispatch: ClipDispatch, result: dict[str, Any]) -> dict[str, Any]:
        """後段が成功した後に呼ぶ。公開結果へ足す項目を返す。"""

    async def hold_review(self, user_id: Any, dispatch: ClipDispatch, exc: Exception) -> dict[str, Any]:
        """分類・文章生成が確定できず要確認へ保留する場合の結果を返す。"""

    async def fail(self, user_id: Any, dispatch: ClipDispatch, exc: Exception) -> None: ...


_handler: ClipIntakeHandler | None = None


def register_handler(handler: ClipIntakeHandler | None) -> None:
    global _handler
    _handler = handler


def get_handler() -> ClipIntakeHandler | None:
    return _handler


def handler_scope(handler: ClipIntakeHandler | None) -> ContextManager[Any]:
    return handler.scope() if handler is not None else contextlib.nullcontext()
