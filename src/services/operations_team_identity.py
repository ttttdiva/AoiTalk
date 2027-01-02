"""Operations 用途別担当の owner 固有 slug。"""
from uuid import UUID


def owner_team_slug(base_slug: str, owner_user_id: UUID | str) -> str:
    """用途別担当の基本 slug に所有者 UUID の hex を付ける。"""
    return f"{base_slug}-{UUID(str(owner_user_id)).hex}"
