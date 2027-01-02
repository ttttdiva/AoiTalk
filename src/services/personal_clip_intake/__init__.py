"""個人版のクリップ取り込み（多経路の振り分け・受付台帳・横断検索）。"""

from __future__ import annotations

from typing import Any, Callable
from uuid import UUID


def register_personal_clip_intake(
    *,
    get_db_manager: Callable[[], Any],
    config: Any = None,
    plan_llm_factory: Callable[..., Any] | None = None,
    workspace_root: Any = None,
):
    """ClipIngestと検索の汎用フックへ個人版の処理を登録し、受付サービスを返す。"""

    from .. import clip_intake_hook, supplemental_search_hook
    from ..clip_ingest_storage import ClipIngestStorage
    from .hook import PersonalClipIntakeHandler
    from .router import IntakeService
    from .search_bridge import cross_search

    service = IntakeService(
        get_db_manager=get_db_manager,
        config=config,
        plan_llm_factory=plan_llm_factory,
        storage=ClipIngestStorage(workspace_root, create_root=False, allow_missing_root=True),
    )

    async def get_session():
        return await get_db_manager().get_session()

    async def search(user_id: Any, query: str, limit: int) -> list[dict[str, Any]]:
        # Docsは呼び出し元の検索が返すため、ここでは足さない。
        found = await cross_search(get_session, UUID(str(user_id)), query, limit=limit, include_docs=False)
        return found["results"]

    clip_intake_hook.register_handler(PersonalClipIntakeHandler(service))
    supplemental_search_hook.register_provider(search)
    return service
