"""原本を利用者のFilesへ置き、索引の行を作る。"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from ...memory.models.workspace_files import WorkspaceFileEntry
from ..app_storage import get_workspaces_root

FILES_FOLDER = "クリップ受付/ファイル"
RECEIPT_FOLDER = "クリップ受付/レシート"
_BAD_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(frozen=True)
class StoredFile:
    entry_id: UUID
    rel_path: str
    path: Path


def safe_name(filename: str, fallback: str) -> str:
    name = unicodedata.normalize("NFC", str(filename or "")).replace("\\", "/").rsplit("/", 1)[-1]
    name = _BAD_NAME_RE.sub("_", name).strip().strip(".")
    return name[:180] or fallback


def user_root(owner_user_id: UUID) -> Path:
    return get_workspaces_root() / "_users" / f"user_{owner_user_id}"


async def store_user_file(
    session: Any,
    owner_user_id: UUID,
    *,
    data: bytes,
    filename: str,
    mime: str,
    sha256: str,
    folder: str = FILES_FOLDER,
) -> StoredFile:
    """同じ内容が同じ場所にあれば使い回し、別内容の同名は接頭辞で分ける。"""

    name = safe_name(filename, f"{sha256[:12]}.bin")
    directory = user_root(owner_user_id) / folder
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    if target.exists() and target.read_bytes() != data:
        target = directory / f"{sha256[:8]}_{name}"
    if not target.exists():
        temporary = directory / f".{uuid4().hex}.part"
        temporary.write_bytes(data)
        os.replace(temporary, target)
    rel_path = f"{folder}/{target.name}"
    entry = await session.scalar(
        select(WorkspaceFileEntry).where(
            WorkspaceFileEntry.scope == "user",
            WorkspaceFileEntry.owner_id == owner_user_id,
            WorkspaceFileEntry.rel_path == rel_path,
            WorkspaceFileEntry.deleted_at.is_(None),
        )
    )
    stat = target.stat()
    now = datetime.utcnow()
    if entry is None:
        entry = WorkspaceFileEntry(
            id=uuid4(), scope="user", owner_id=owner_user_id, rel_path=rel_path, name=target.name,
            ext=target.suffix.lower().lstrip("."), mime=mime, size_bytes=stat.st_size,
            mtime_ns=stat.st_mtime_ns, content_hash=sha256, status="indexable",
            first_seen_at=now, last_seen_at=now, last_scanned_at=now,
        )
        session.add(entry)
    else:
        entry.content_hash = sha256
        entry.size_bytes = stat.st_size
        entry.mtime_ns = stat.st_mtime_ns
        entry.status = "indexable"
        entry.last_seen_at = now
    await session.flush()
    try:
        from ..workspace_file_index import hint_workspace_paths

        hint_workspace_paths([target])
    except Exception:  # noqa: BLE001 - 索引の通知は無くても走査で拾われる
        pass
    return StoredFile(entry.id, rel_path, target)
