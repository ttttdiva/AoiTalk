"""本人だけが使える個人スキル(user scope)の保存場所。

全社共有の ``config/skills`` とプロジェクトの ``.agents/skills`` とは別に、
利用者ごとのワークスペース ``_users/user_<id>/.agents/skills`` に置く。
パスは認証済みの利用者IDからだけ作り、要求値をそのまま使わない。
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from .app_storage import get_workspaces_root

# 認証を無効にしたローカル運用の利用者名。既存の skill API と同じ扱いにする。
LOCAL_DEFAULT_USER = "default_user"


def skill_owner_key(user_id: object) -> str | None:
    """個人スキルを持てる利用者なら正規化したIDを返し、持てないなら None。"""
    value = str(user_id or "").strip()
    if value == LOCAL_DEFAULT_USER:
        return value
    try:
        return str(UUID(value))
    except (ValueError, TypeError):
        return None


def user_skill_root(user_id: object, *, workspaces_root: str | Path | None = None) -> Path:
    """利用者の個人スキルの置き場所を返す（作成はしない）。"""
    owner = skill_owner_key(user_id)
    if owner is None:
        raise ValueError("user_id must identify one signed-in user")
    root = (
        Path(workspaces_root).resolve()
        if workspaces_root is not None
        else get_workspaces_root()
    )
    namespace = root / "_users"
    name = LOCAL_DEFAULT_USER if owner == LOCAL_DEFAULT_USER else f"user_{owner}"
    target = (namespace / name / ".agents" / "skills").resolve()
    # 利用者ディレクトリがリンクに差し替えられていても、外へは出さない。
    target.relative_to(namespace.resolve())
    if target.parents[1].name != name:
        raise ValueError("user skill directory escaped its owner namespace")
    return target
