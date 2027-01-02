"""Match the signed-in Gemini Web browser profile to its AoiTalk Job owner."""

from typing import Any

from .team_composition import setting


def _owner(config: Any) -> str:
    value = setting(config, "gemini_web.owner_user_id")
    return value.strip() if isinstance(value, str) else ""


def gemini_web_owner_bound(config: Any) -> bool:
    return bool(_owner(config))


def gemini_web_owner_allowed(config: Any, owner_user_id: str) -> bool:
    # All Jobs share one authenticated Google profile and its PC connector.
    # An empty configured owner must never match an unowned Job.
    owner = _owner(config)
    return bool(owner and owner == str(owner_user_id or "").strip())


async def bind_gemini_web_owner(identity: str) -> None:
    """Bind an active AoiTalk account without changing the route switches."""
    from uuid import UUID

    from sqlalchemy import select
    from src.app_config_store import (
        APP_CONFIG_MISSING, load_stored_app_config_sync, update_app_config_keys_sync,
    )
    from src.memory.database import get_database_manager
    from src.memory.models.users import User

    identity = identity.strip()
    try:
        criterion = User.id == UUID(identity)
    except ValueError:
        criterion = User.username == identity
    db = get_database_manager()
    if not await db.initialize(max_retries=1):
        raise ValueError("AoiTalk のデータベースを開けません。")
    with db.get_sync_session() as session:
        owner = session.scalar(select(User.id).where(criterion, User.is_active.is_(True)))
    if owner is None:
        raise ValueError("指定した AoiTalk アカウントが見つからないか、無効です。")

    owner_key = "gemini_web.owner_user_id"
    stored = load_stored_app_config_sync()
    previous = setting(stored, owner_key, APP_CONFIG_MISSING)
    if previous != str(owner) and not update_app_config_keys_sync(
        {owner_key: str(owner)}, expected_values={owner_key: previous}, raise_on_error=True,
    ):
        raise ValueError("同時にモデル設定が変更されました。再度 login を実行してください。")
