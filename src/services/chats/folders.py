"""Work folders the owner can pick before starting a chat."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from src.api.schemas import chats as shapes
from src.jobs.team_composition import setting
from src.memory.models import ConversationSession, KanbanCard, Project, User
from src.runtime_paths import HOME_ROOT

from . import store


async def require_owner(db: Any, owner: UUID) -> None:
    from src.features import Features

    host = setting(db.info["chat_config"], "agent_jobs.native_windows_owner_user_id")
    user = await db.get(User, owner)
    if (Features.profile_name() != "personal" or not user or not user.is_active or
            (str(host) != str(owner) if host else user.role != "admin")):
        raise ValueError("作業フォルダを選べるのは個人版の本人だけです")


async def choices(server: Any, owner: UUID) -> shapes.ChatFolders:
    from ..aoidots_kanban import Kanban

    async with store.session(server) as db:
        await require_owner(db, owner)
        recent = await db.scalars(select(KanbanCard.folder).join(
            ConversationSession, ConversationSession.id == KanbanCard.chat_id
        ).where(*store.visible(owner), KanbanCard.folder != "").group_by(KanbanCard.folder)
            .order_by(func.max(KanbanCard.updated_at).desc(), KanbanCard.folder).limit(10))
        projects = await db.scalars(select(Project).where(Project.owner_id == owner, Project.deleted_at.is_(None)))
        names = await Kanban.named_folders(db, owner)
        paths = {}
        for project in projects:
            path = await Kanban.project_folder(db, owner, project.id, names=names)
            if path:
                paths[str(project.id)] = path
        return shapes.ChatFolders(recent=list(recent), projects=paths)


def check(folder: str) -> str:
    path = folder.strip()
    if path.replace("/", "\\").startswith("\\\\"):
        raise ValueError("このPCの作業フォルダを指定してください")
    try:
        if path and "\0" not in path and Path(path).is_dir():
            return path
    except PermissionError as exc:
        raise ValueError("作業フォルダを開く権限がありません") from exc
    except OSError as exc:
        raise ValueError("作業フォルダを開けません") from exc
    raise ValueError("作業フォルダが見つかりません")


#: The repositories of this PC lie beside this one.
AROUND = HOME_ROOT.parent


def beside(folder: str) -> str:
    """A repository a worker found its work belongs to. Another place only the owner names."""
    from ..card_worktree import repository

    path = Path(check(folder)).resolve()
    if path.parent != AROUND.resolve() or not (path / ".git").exists() or repository(path) is None:
        raise ValueError(f"{AROUND} のすぐ下にある Git リポジトリの場所を指定してください")
    return str(path)


async def validate(server: Any, owner: UUID, folder: str) -> shapes.ChatFolder:
    async with store.session(server) as db:
        await require_owner(db, owner)
    return shapes.ChatFolder(folder=await asyncio.to_thread(check, folder))
