"""Owner-scoped character images, separate from character cards and rig assets.

Two kinds share one storage contract: the face icon used by the pickers and the
full-body portrait shown on the character page. Each file lives under
``<data root>/<kind>/<owner>/<sha256>.png`` and is listed in the owner's
``app_config_settings`` row as ``{character_id: sha256}``. Clients only receive
the opaque ``/api/characters/<kind url>/<sha256>.png`` URL.
"""

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from ..features import Features
from ..memory.database import get_db_session
from ..memory.models import AppConfigSetting
from ..models.ecc_models import Character
from .agent_storage import data_root
from .storage_files import open_download
from .storage_io import StorageError
from .storage_roots import StorageRoot

logger = logging.getLogger(__name__)
_REVISION = re.compile(r"[a-f0-9]{64}")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class OwnerImageKind:
    settings_prefix: str
    directory: str
    url_segment: str
    max_bytes: int

    def settings_key(self, owner: UUID) -> str:
        return f"{self.settings_prefix}:{owner}"

    def url(self, revision: str) -> str:
        return f"/api/characters/{self.url_segment}/{revision}.png"


PICKER_ICONS = OwnerImageKind("character_picker_icons", "character_picker_icons", "picker-icons", 2 * 1024 * 1024)
PORTRAITS = OwnerImageKind("character_portraits", "character_portraits", "portraits", 8 * 1024 * 1024)


def picker_icon_settings_key(owner: UUID) -> str:
    return PICKER_ICONS.settings_key(owner)


def portrait_settings_key(owner: UUID) -> str:
    return PORTRAITS.settings_key(owner)


def owner_image_path(owner: UUID, revision: str) -> str:
    if not _REVISION.fullmatch(revision):
        raise ValueError("Invalid character image revision")
    return f"{owner}/{revision}.png"


picker_icon_path = owner_image_path


def _personal_owner(owner: str) -> UUID | None:
    if Features.profile_name() != "personal":
        return None
    try:
        return UUID(owner)
    except ValueError:
        return None


def _root(kind: OwnerImageKind) -> StorageRoot:
    return StorageRoot(
        id=kind.directory.replace("_", "-"),
        name=kind.directory,
        root_path=str(data_root() / kind.directory),
        external=False,
    )


def picker_icon_root() -> StorageRoot:
    # Generated media can be configured inside a shared Files root.
    return _root(PICKER_ICONS)


def portrait_root() -> StorageRoot:
    return _root(PORTRAITS)


def _root_for(kind: OwnerImageKind) -> StorageRoot:
    # Looked up at call time so each kind's root can be replaced independently.
    return picker_icon_root() if kind is PICKER_ICONS else portrait_root()


async def _image_settings(db, kind: OwnerImageKind, owner: UUID) -> dict[str, str]:
    row = await db.get(AppConfigSetting, kind.settings_key(owner))
    if row is None or not isinstance(row.value, dict):
        return {}
    return {
        character_id: revision
        for character_id, revision in row.value.items()
        if isinstance(revision, str) and _REVISION.fullmatch(revision)
    }


async def _owner_image_urls(kind: OwnerImageKind, owner: str, slugs: list[str]) -> dict[str, str]:
    owner_id = _personal_owner(owner)
    if owner_id is None or not slugs:
        return {}
    async with await get_db_session() as db:
        images = await _image_settings(db, kind, owner_id)
        if not images:
            return {}
        rows = (
            await db.execute(select(Character.slug, Character.id).where(Character.slug.in_(slugs)))
        ).all()
    selected = {
        slug: images[str(character_id)]
        for slug, character_id in rows
        if str(character_id) in images
    }
    if not selected:
        return {}
    root = _root_for(kind)

    def existing() -> dict[str, str]:
        available = set()
        for revision in set(selected.values()):
            try:
                if root.resolve(owner_image_path(owner_id, revision)).is_file():
                    available.add(revision)
            except (OSError, StorageError):
                # A missing or unsafe image must not hide unrelated entries.
                continue
        return {slug: kind.url(revision) for slug, revision in selected.items() if revision in available}

    # The app-local store uses queued worker threads. A picker can request
    # dozens of images together and must not drop them at mount I/O admission.
    return await asyncio.to_thread(existing)


async def _picker_icon_urls(owner: str, slugs: list[str]) -> dict[str, str]:
    return await _owner_image_urls(PICKER_ICONS, owner, slugs)


async def character_avatar_urls(owner: str, slugs: list[str]) -> dict[str, str]:
    """Use dedicated picker icons before falling back to the owner's rig images."""
    from ..aoirig.service import avatar_urls

    try:
        urls = await _picker_icon_urls(owner, slugs)
    except Exception as exc:
        logger.warning("Picker icon lookup skipped: exception_type=%s", type(exc).__name__)
        urls = {}
    remaining = [slug for slug in slugs if slug not in urls]
    if remaining:
        try:
            urls.update(await avatar_urls(owner, remaining))
        except Exception as exc:
            logger.warning("Rig avatar lookup skipped: exception_type=%s", type(exc).__name__)
    return urls


async def character_portrait_urls(owner: str, slugs: list[str]) -> dict[str, str]:
    """Full-body portraits registered by the owner. No fallback: the page keeps its layout."""
    try:
        return await _owner_image_urls(PORTRAITS, owner, slugs)
    except Exception as exc:
        logger.warning("Portrait lookup skipped: exception_type=%s", type(exc).__name__)
        return {}


async def _read_owner_image(kind: OwnerImageKind, owner: str, revision: str) -> bytes | None:
    owner_id = _personal_owner(owner)
    if owner_id is None or not _REVISION.fullmatch(revision):
        return None
    async with await get_db_session() as db:
        if revision not in (await _image_settings(db, kind, owner_id)).values():
            return None
    try:
        root = _root_for(kind)

        def read() -> bytes | None:
            handle, info, _ = open_download(root, owner_image_path(owner_id, revision))
            with handle:
                if info.st_size > kind.max_bytes:
                    return None
                data = handle.read(kind.max_bytes + 1)
            if (
                len(data) > kind.max_bytes
                or not data.startswith(_PNG_SIGNATURE)
                or hashlib.sha256(data).hexdigest() != revision
            ):
                return None
            return data

        return await asyncio.to_thread(read)
    except (OSError, StorageError):
        return None


async def read_picker_icon(owner: str, revision: str) -> bytes | None:
    return await _read_owner_image(PICKER_ICONS, owner, revision)


async def read_portrait(owner: str, revision: str) -> bytes | None:
    return await _read_owner_image(PORTRAITS, owner, revision)
