"""Private upload files on the destination volume, shared by all HTTP writers."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from filelock import FileLock, Timeout

from .app_storage import get_workspaces_root
from .docs_media_storage import docs_media_root
from .workspace_private_storage import private_directory

logger = logging.getLogger(__name__)


def workspace_upload_directory(root: Path) -> Path:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    return private_directory(root, "uploads", create=True)


def album_upload_directory(root: Path) -> Path:
    return workspace_upload_directory(docs_media_root(root))


@dataclass(frozen=True)
class Staging:
    directory: Path
    owner: UUID | str
    upload_id: UUID

    @property
    def part(self) -> Path:
        user = "development" if self.owner == "development" else UUID(str(self.owner)).hex
        return self.directory / f"{user}-{self.upload_id.hex}.part"

    @property
    def lock(self) -> Path:
        return self.part.with_suffix(".lock")

    @property
    def total(self) -> Path:
        return self.part.with_suffix(".total")

    def discard(self) -> None:
        self.part.unlink(missing_ok=True)
        self.total.unlink(missing_ok=True)


def cleanup_uploads(directory: Path) -> None:
    if not directory.is_dir():
        return
    before = time.time() - 86400
    for path in directory.iterdir():
        if not re.fullmatch(r"(?:[a-f0-9]{32}|development)-[a-f0-9]{32}\.(?:part|total)", path.name):
            continue
        try:
            if path.lstat().st_mtime >= before:
                continue
            with FileLock(str(path.with_suffix(".lock")), timeout=0):
                part = path.with_suffix(".part")
                total = path.with_suffix(".total")
                if (part if part.exists() else total).lstat().st_mtime < before:
                    part.unlink(missing_ok=True)
                    total.unlink(missing_ok=True)
        except (FileNotFoundError, Timeout):
            continue
        except OSError:
            logger.warning("一時アップロードを削除できませんでした", exc_info=True)


def cleanup_workspace_uploads() -> None:
    root = get_workspaces_root()
    cleanup_uploads(private_directory(root, "uploads"))
    media = docs_media_root(root)
    if media != root:
        cleanup_uploads(private_directory(media, "uploads"))
