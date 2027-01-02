"""ECC (Extended Command Center) API ルートパッケージ。

`create_ecc_router()` は各サブルーターを組み立てて集約する。
実際のエンドポイント定義は機能別モジュールに分割されている。
"""

from __future__ import annotations

from typing import Any

from src.api.operations import Operations

from ...features import Features
from ...persona_slot import current as persona
from ..ecc_helpers import ecc_cookie_auth_dependency
from .common import make_get_user_id
from .context_routes import build_context_router

from .memory_routes import build_memory_router
from .quality_routes import build_quality_router
from .usage_routes import build_usage_router

__all__ = ["create_ecc_router"]


def create_ecc_router(app_instance: Any) -> Operations:
    """有効なプロファイルで利用できる ECC 操作をまとめる。

    Args:
        app_instance: WebInterface インスタンス。
            認証・DB・MCP プラグイン等へのアクセスに使用する。

    Returns:
        契約に公開する ECC 操作の一覧。
    """

    # ── 認証依存関数・共有ヘルパー ──
    require_auth = ecc_cookie_auth_dependency(app_instance)
    get_user_id = make_get_user_id(app_instance)

    root_router = Operations()
    persona().register_ecc_routes(root_router, app_instance, require_auth)
    # edition:personal begin integrations
    if not Features.is_enterprise():
        from .mcp_routes import build_mcp_router

        root_router.include_router(build_mcp_router(app_instance, require_auth))
    # edition:personal end integrations
    root_router.include_router(build_usage_router(app_instance, require_auth))
    root_router.include_router(build_quality_router(require_auth))
    root_router.include_router(
        build_memory_router(require_auth, get_user_id, app_instance)
    )
    root_router.include_router(build_context_router(require_auth, get_user_id))
    # edition:personal begin voice
    from .local_tts_routes import build_local_tts_router

    root_router.include_router(build_local_tts_router(require_auth))
    # edition:personal end voice

    return root_router
