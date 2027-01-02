"""Periodic local imports into the configured Personal Docs library."""

import asyncio
import hashlib
import logging
import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path
from uuid import UUID

from sqlalchemy import or_, select

from ..memory.models import (
    DocsAlbumAsset,
    DocsAlbumImport,
    DocsAlbumItem,
    DocsLibrary,
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
    User,
)
from .docs_acl import can_read_node, can_write_node
from .docs_album_inbox import (
    InboxError,
    InboxSettings,
    SourceStamp,
    archive_source,
    archive_video_source,
    hash_video_source,
    observe_sources,
    pinned_video_source,
    read_source,
    retire_source,
    verify_managed,
    verify_source,
)
from .docs_album_events import find_event
from .docs_album_media import (
    AlbumMediaError,
    PreparedAlbumMedia,
    album_media_path,
    prepare_album_media,
    prepare_local_album_video,
)
from .docs_album_records import get_or_create_album_asset
from .docs_album_vision import suggest_album_tags
from .docs_graph_service import DocsGraphService

logger = logging.getLogger(__name__)
FILENAME_DATE = re.compile(r"(?:[a-zA-Z]+[_-])?(\d{8}|\d{4}-\d{2}-\d{2})(?=$|[_. -])")


class OwnerUnavailable(InboxError):
    """No active, explicitly configured Personal Docs owner."""


async def _pinned_io(function, *args, **kwargs):
    """Keep pinned handles alive until an in-flight thread has actually stopped."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError as cancelled:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        if not task.cancelled():
            task.exception()  # Consume any failure while preserving cancellation.
        raise cancelled


async def _personal_library(session, owner_id: UUID, *, lock=False) -> DocsLibrary:
    owner = select(User.id).where(User.id == owner_id, User.is_active.is_(True))
    # Guard against account deactivation while registering or removing a file.
    if (
        await session.execute(owner.with_for_update(read=True) if lock else owner)
    ).scalar_one_or_none() is None:
        raise OwnerUnavailable
    library = select(DocsLibrary).where(
        DocsLibrary.owner_user_id == owner_id, DocsLibrary.library_type == "personal"
    )
    # Serialize the ledger and same-day node selection across server processes.
    row = (
        await session.execute(
            library.with_for_update(key_share=True) if lock else library
        )
    ).scalar_one_or_none()
    if row is None:
        raise OwnerUnavailable
    return row


def _capture_time(media: PreparedAlbumMedia, name: str, stamp: SourceStamp):
    if media.captured_at is not None:
        return media.captured_at, media.utc_offset_minutes
    match = FILENAME_DATE.match(name)
    if match:
        try:
            return datetime.combine(date.fromisoformat(match[1]), time.min), None
        except ValueError:
            pass
    return datetime.fromtimestamp(stamp.mtime_ns / 1_000_000_000, UTC).replace(
        tzinfo=None
    ), 0


PHOTO_ROOT_KEY = "docs_photo_album_root"


async def _photo_root(session, graph, library, owner_id):
    """Keep album storage under the single Personal photo library entry."""
    root = await session.scalar(
        select(KnowledgeNode).where(
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.system_key == PHOTO_ROOT_KEY,
        ).with_for_update(of=KnowledgeNode)
    )
    if root is None:
        return await graph.create_node(
            docs_library_id=library.id,
            user_id=owner_id,
            node_type="page",
            title="写真",
            system_key=PHOTO_ROOT_KEY,
        )
    if root.archived_at or root.project_id is not None:
        # Do not resurrect an explicitly archived library or write into a project.
        return None
    if not await can_write_node(session, root, owner_id, library=library):
        return None
    return root


async def _camera_album(session, workspace_root, library, owner_id):
    """A catch-all album is storage, not a classification requirement."""
    tag = await session.scalar(
        select(KnowledgeSupertag).where(
            KnowledgeSupertag.docs_library_id == library.id,
            KnowledgeSupertag.system_key == "album",
        )
    )
    if tag is None:
        raise InboxError("Album record schema is unavailable")
    graph = DocsGraphService(session, workspace_root=workspace_root)
    key = "docs_album_import:camera"
    # Respect an archived/retagged album. Create a fresh private album rather
    # than resurrecting it or refusing unrelated photographs.
    rows = (
        await session.scalars(
            select(KnowledgeNode)
            .where(
                KnowledgeNode.docs_library_id == library.id,
                or_(
                    KnowledgeNode.system_key == key,
                    KnowledgeNode.system_key.startswith(key + ":", autoescape=True),
                ),
            )
            .order_by(KnowledgeNode.created_at.desc(), KnowledgeNode.id)
            .with_for_update(of=KnowledgeNode)
        )
    ).all()
    for node in rows:
        if node.archived_at or node.project_id is not None:
            continue
        if not await session.get(
            KnowledgeNodeSupertag,
            {"node_id": node.id, "supertag_id": tag.id},
        ):
            continue
        if await can_write_node(session, node, owner_id, library=library):
            return node
    if rows:
        from uuid import uuid4

        key += ":" + uuid4().hex
    parent = await _photo_root(session, graph, library, owner_id)
    node = await graph.create_node(
        docs_library_id=library.id,
        user_id=owner_id,
        parent=parent,
        node_type="page",
        title="未分類",
        system_key=key,
    )
    await graph.add_tag(node=node, tag=tag, user_id=owner_id)
    return node


async def _day_album(session, workspace_root, library, owner_id, day: date):
    tag = (
        await session.execute(
            select(KnowledgeSupertag).where(
                KnowledgeSupertag.docs_library_id == library.id,
                KnowledgeSupertag.system_key == "album",
            )
        )
    ).scalar_one_or_none()
    if tag is None:
        raise InboxError("Album supertag is unavailable")
    field_id = (
        await session.execute(
            select(KnowledgeField.id).where(
                KnowledgeField.docs_library_id == library.id,
                KnowledgeField.supertag_id == tag.id,
                KnowledgeField.system_key == "album_date",
                KnowledgeField.field_type == "date",
            )
        )
    ).scalar_one_or_none()
    if field_id is None:
        raise InboxError("Album date field is unavailable")

    key = f"docs_album_import:{day.isoformat()}"
    dated = (
        select(KnowledgeNode)
        .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.node_id == KnowledgeNode.id)
        .join(KnowledgeFieldValue, KnowledgeFieldValue.node_id == KnowledgeNode.id)
        .where(
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.project_id.is_(None),
            KnowledgeNode.archived_at.is_(None),
            or_(
                KnowledgeNode.system_key.is_(None),
                ~KnowledgeNode.system_key.startswith(
                    "docs_album_import:event_album:", autoescape=True
                ),
            ),
            KnowledgeNodeSupertag.supertag_id == tag.id,
            KnowledgeFieldValue.field_id == field_id,
            KnowledgeFieldValue.value_datetime.between(
                datetime.combine(day, time.min), datetime.combine(day, time.max)
            ),
        )
    )
    candidates = (await session.scalars(dated.with_for_update(of=KnowledgeNode))).all()
    node = (
        candidates[0]
        if len(candidates) == 1
        else next(
            (candidate for candidate in candidates if candidate.system_key == key), None
        )
    )
    if node is not None and await can_write_node(
        session, node, owner_id, library=library
    ):
        return node
    return await _camera_album(session, workspace_root, library, owner_id)


async def _event_album(session, workspace_root, library, owner_id, event):
    identity = "\0".join((event.day.isoformat(), event.name))
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    album_key = f"docs_album_import:event_album:{key}"
    album = await session.scalar(
        select(KnowledgeNode)
        .where(
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.system_key == album_key,
        )
        .with_for_update(of=KnowledgeNode)
    )
    if album is not None:
        if (
            album.archived_at
            or album.project_id is not None
            or album.title != event.name
            or not await can_write_node(session, album, owner_id, library=library)
        ):
            return None
        values = (
            await session.execute(
                select(KnowledgeField.system_key, KnowledgeFieldValue)
                .join(
                    KnowledgeFieldValue,
                    KnowledgeFieldValue.field_id == KnowledgeField.id,
                )
                .where(
                    KnowledgeFieldValue.node_id == album.id,
                    KnowledgeField.system_key.in_(["album_date", "album_event"]),
                )
            )
        ).all()
        fields = {key: value for key, value in values}
        date_value, ref = fields.get("album_date"), fields.get("album_event")
        tagged = await session.scalar(
            select(KnowledgeNodeSupertag.node_id)
            .join(
                KnowledgeSupertag,
                KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
            )
            .where(
                KnowledgeNodeSupertag.node_id == album.id,
                KnowledgeSupertag.system_key == "album",
            )
        )
        if (
            not tagged
            or not date_value
            or not date_value.value_datetime
            or date_value.value_datetime.date() != event.day
        ):
            return None
        if ref and ref.target_node_id:
            target = await session.get(KnowledgeNode, ref.target_node_id)
            if not target or not await can_read_node(
                session, target, owner_id, library=library
            ):
                return None
        return album

    graph = DocsGraphService(session, workspace_root=workspace_root)
    album_tag = await session.scalar(
        select(KnowledgeSupertag).where(
            KnowledgeSupertag.docs_library_id == library.id,
            KnowledgeSupertag.system_key == "album",
        )
    )
    if album_tag is None:
        return None
    existing = (
        (
            await session.scalars(
                select(KnowledgeNode)
                .join(
                    KnowledgeNodeSupertag,
                    KnowledgeNodeSupertag.node_id == KnowledgeNode.id,
                )
                .join(
                    KnowledgeFieldValue, KnowledgeFieldValue.node_id == KnowledgeNode.id
                )
                .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
                .where(
                    KnowledgeNode.docs_library_id == library.id,
                    KnowledgeNode.project_id.is_(None),
                    KnowledgeNode.archived_at.is_(None),
                    KnowledgeNode.title == event.name,
                    KnowledgeNodeSupertag.supertag_id == album_tag.id,
                    KnowledgeField.docs_library_id == library.id,
                    KnowledgeField.system_key == "album_date",
                    KnowledgeFieldValue.value_datetime.between(
                        datetime.combine(event.day, time.min),
                        datetime.combine(event.day, time.max),
                    ),
                )
                .with_for_update(of=KnowledgeNode)
            )
        )
        .unique()
        .all()
    )
    if existing:
        if len(existing) == 1 and await can_write_node(
            session, existing[0], owner_id, library=library
        ):
            return existing[0]
        return None
    # No built-in event schema exists. Only link a uniquely matching, explicitly
    # tagged existing event with an exact structured date; never invent a record.
    candidates = (
        (
            await session.scalars(
                select(KnowledgeNode)
                .join(
                    KnowledgeNodeSupertag,
                    KnowledgeNodeSupertag.node_id == KnowledgeNode.id,
                )
                .join(
                    KnowledgeSupertag,
                    KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
                )
                .where(
                    KnowledgeNode.docs_library_id == library.id,
                    KnowledgeNode.project_id.is_(None),
                    KnowledgeNode.archived_at.is_(None),
                    KnowledgeNode.title == event.name,
                    KnowledgeNode.day_date == event.day,
                    KnowledgeSupertag.name == "イベント",
                )
            )
        )
        .unique()
        .all()
    )
    target = candidates[0] if len(candidates) == 1 else None
    if target and not await can_read_node(session, target, owner_id, library=library):
        target = None
    parent = await _photo_root(session, graph, library, owner_id)
    album = await graph.create_node(
        docs_library_id=library.id,
        user_id=owner_id,
        parent=parent,
        node_type="page",
        title=event.name,
        system_key=album_key,
    )
    await graph.add_tag(node=album, tag=album_tag, user_id=owner_id)
    fields = {"album_date": event.day.isoformat()}
    if target:
        fields["album_event"] = str(target.id)
    await graph.set_fields(node=album, values=fields, user_id=owner_id)
    return album


@dataclass
class ImportCounts:
    observed: int = 0
    ready: int = 0
    registered: int = 0
    duplicates: int = 0
    removed: int = 0
    invalid: int = 0
    retry: int = 0
    source_bytes: int = 0
    managed_bytes: int = 0


class DocsAlbumImporter:
    def __init__(self, get_session, workspace_root: Path, *, vision_config=None):
        self.vision_config = vision_config
        self.event_cache = {}
        self.get_session = get_session
        self.workspace_root = workspace_root
        self.settings = None
        self.library_id = None
        self.observed: dict[str, SourceStamp] = {}
        self.stop_requested = asyncio.Event()
        self.interval = 60
        self.state = None
        self.vision_state = None

    def _report_state(self, state):
        if self.state != state:
            logger.info("Docs album import state=%s", state)
            self.state = state

    def _report_vision(self, state):
        if self.vision_state != state:
            logger.info("Docs album import vision=%s", state)
            self.vision_state = state

    async def _register(
        self,
        settings,
        library_id,
        name,
        stamp,
        data,
        digest,
        *,
        prepared=None,
        meal=False,
        prearchived=None,
        verified_asset=None,
    ):
        async with await self.get_session() as session, session.begin():
            library = await _personal_library(session, settings.owner_id, lock=True)
            if library.id != library_id:
                raise OwnerUnavailable
            await asyncio.to_thread(settings.require_current, self.workspace_root)
            receipt = await session.get(DocsAlbumImport, (library_id, digest))
            if receipt is None:
                if prepared is None:
                    if prearchived is not None:
                        raise InboxError("Receipt changed during video import")
                    prepared = await asyncio.to_thread(
                        prepare_album_media,
                        self.workspace_root,
                        library_id,
                        data,
                        webp=(settings.quality, settings.max_edge),
                    )
                captured_at, offset = _capture_time(prepared, name, stamp)
                day = captured_at.date()
                # File modification time is not precise capture-date evidence.
                event = None
                filename_match = FILENAME_DATE.match(name)
                try:
                    filename_day = (
                        date.fromisoformat(filename_match[1])
                        if filename_match
                        else None
                    )
                except ValueError:
                    filename_day = None
                if prepared.captured_at is not None or filename_day is not None:
                    if day not in self.event_cache:
                        self.event_cache[day] = await asyncio.to_thread(
                            find_event,
                            os.getenv(
                                "AOITALK_DOCS_ALBUM_IMPORT_EVENT_CATALOG_DIR", ""
                            ).strip(),
                            day,
                        )
                    event = self.event_cache[day]
                node = (
                    (
                        await _event_album(
                            session,
                            self.workspace_root,
                            library,
                            settings.owner_id,
                            event,
                        )
                    )
                    if event
                    else None
                )
                tags = ["カメラ"]
                if event is not None and node is not None:
                    tags.extend(["イベント", event.name])
                if meal and "食事" not in tags:
                    tags.append("食事")
                if node is None:
                    if prepared.captured_at is not None or filename_day is not None:
                        node = await _day_album(
                            session,
                            self.workspace_root,
                            library,
                            settings.owner_id,
                            day,
                        )
                    else:
                        node = await _camera_album(
                            session, self.workspace_root, library, settings.owner_id
                        )
                asset = await get_or_create_album_asset(session, library_id, prepared)
                item = await session.scalar(
                    select(DocsAlbumItem).where(
                        DocsAlbumItem.node_id == node.id,
                        DocsAlbumItem.asset_id == asset.id,
                    )
                )
                if item is None:
                    filename = (
                        f"{Path(name).stem[:250]}.webp"
                        if prepared.mime_type == "image/webp"
                        and prepared.sha256 != digest
                        else name
                    )
                    item = DocsAlbumItem(
                        node_id=node.id,
                        asset_id=asset.id,
                        filename=filename,
                        captured_at=captured_at,
                        utc_offset_minutes=offset,
                        tags=tags,
                    )
                    session.add(item)
                    await session.flush()
                else:
                    item.tags = list(dict.fromkeys([*(item.tags or []), *tags]))
                receipt = DocsAlbumImport(
                    docs_library_id=library_id,
                    source_sha256=digest,
                    managed_sha256=asset.sha256,
                    item_id=item.id,
                    original_filename=name,
                    archive_relative_path=f"{day.isoformat()}/{digest}/{name}",
                    captured_at=prepared.captured_at,
                    utc_offset_minutes=prepared.utc_offset_minutes,
                    latitude=prepared.latitude,
                    longitude=prepared.longitude,
                )
                session.add(receipt)
                managed_size = prepared.size_bytes
            else:
                # A receipt is permanent even if the user deletes the item.
                item = await session.get(DocsAlbumItem, receipt.item_id)
                asset = (
                    await session.get(DocsAlbumAsset, item.asset_id) if item else None
                )
                if item and (
                    asset is None
                    or asset.sha256 != receipt.managed_sha256
                    or asset.docs_library_id != library_id
                ):
                    raise InboxError("Managed media does not match the receipt")
                managed_size = None

            if prearchived is not None:
                if receipt.archive_relative_path != prearchived:
                    raise InboxError("Receipt changed during video import")
                actual_asset = (asset.sha256, asset.mime_type) if asset else None
                if actual_asset != verified_asset:
                    raise InboxError("Managed media changed during video import")
            elif asset is not None:
                await asyncio.to_thread(
                    verify_managed,
                    self.workspace_root,
                    library_id,
                    asset.sha256,
                    asset.mime_type,
                )
            if prearchived is None:
                await asyncio.to_thread(
                    archive_source,
                    settings.archive,
                    receipt.archive_relative_path,
                    digest,
                    data,
                    library_id,
                )
            await asyncio.to_thread(settings.require_current, self.workspace_root)
            if prearchived is None:
                await asyncio.to_thread(verify_source, settings, name, stamp, digest)
            receipt.archive_verified_at = datetime.now(UTC).replace(tzinfo=None)
            return receipt.archive_relative_path, managed_size

    async def _retire(self, settings, library_id, name, stamp, relative, digest):
        async with await self.get_session() as session, session.begin():
            if (
                await _personal_library(session, settings.owner_id, lock=True)
            ).id != library_id:
                raise OwnerUnavailable
            if not self.stop_requested.is_set():
                await _pinned_io(
                    retire_source,
                    settings,
                    self.workspace_root,
                    name,
                    stamp,
                    relative,
                    digest,
                )
                return True
        return False

    async def _import_video(self, settings, library_id, name, stamp):
        """Import one stable copied MP4, keeping the source pinned until commit."""
        with pinned_video_source(settings, name, stamp) as (path, stream):
            digest = await _pinned_io(hash_video_source, stream, stamp)
            async with await self.get_session() as session:
                if (
                    await _personal_library(session, settings.owner_id)
                ).id != library_id:
                    raise OwnerUnavailable
                receipt = await session.get(DocsAlbumImport, (library_id, digest))
                relative = receipt.archive_relative_path if receipt else None
                item = (
                    await session.get(DocsAlbumItem, receipt.item_id)
                    if receipt
                    else None
                )
                asset = (
                    await session.get(DocsAlbumAsset, item.asset_id) if item else None
                )
                if item and (
                    asset is None
                    or asset.sha256 != receipt.managed_sha256
                    or asset.docs_library_id != library_id
                ):
                    raise InboxError("Managed media does not match the receipt")
                asset_details = (asset.sha256, asset.mime_type) if asset else None

            prepared = None
            if receipt is None:
                prepared = await _pinned_io(
                    prepare_local_album_video,
                    self.workspace_root,
                    library_id,
                    path,
                    encoder=settings.video_encoder,
                )
                day = _capture_time(prepared, name, stamp)[0].date()
                relative = f"{day.isoformat()}/{digest}/{name}"
                asset_details = (prepared.sha256, prepared.mime_type)
            if asset_details:
                await _pinned_io(
                    verify_managed, self.workspace_root, library_id, *asset_details
                )
            await _pinned_io(settings.require_current, self.workspace_root)
            await _pinned_io(
                archive_video_source, settings.archive, relative, digest, stream, stamp
            )
            relative, managed_size = await self._register(
                settings,
                library_id,
                name,
                stamp,
                None,
                digest,
                prepared=prepared,
                prearchived=relative,
                verified_asset=asset_details,
            )

        # Registration committed before the exact, verified original is removed.
        removed = await self._retire(
            settings, library_id, name, stamp, relative, digest
        )
        return managed_size, removed

    async def scan_once(self, *, videos_only: bool = False) -> ImportCounts:
        """Observe and import ready sources; optionally restrict to copied MP4s."""
        counts = ImportCounts()
        self.event_cache.clear()
        try:
            settings = await asyncio.to_thread(InboxSettings.load, self.workspace_root)
            if settings is None:
                self.observed.clear()
                self._report_state("disabled")
                return counts
            if os.name != "nt":
                self._report_state("unsupported_platform")
                return counts
            self.interval = settings.interval
            async with await self.get_session() as session:
                library_id = (await _personal_library(session, settings.owner_id)).id
            if self.settings != settings or self.library_id != library_id:
                self.observed.clear()
                self.settings, self.library_id = settings, library_id
            self.observed, sources = await asyncio.to_thread(
                observe_sources, settings, self.observed
            )
        except OwnerUnavailable:
            self.observed.clear()
            self._report_state("owner_unavailable")
            return counts
        except InboxError:
            self.observed.clear()
            self._report_state("invalid_configuration")
            return counts

        self._report_state("ready")
        vision_enabled = os.getenv(
            "AOITALK_DOCS_ALBUM_IMPORT_VISION", ""
        ).strip().lower() in {"1", "true", "yes", "on"}
        vision_budget = 3 if vision_enabled and self.vision_config is not None else 0
        if not vision_budget:
            self._report_vision("unavailable" if vision_enabled else "disabled")
        if videos_only:
            sources = [
                (name, stamp)
                for name, stamp in sources
                if Path(name).suffix.lower() == ".mp4"
            ]
        counts.observed = sum(
            not videos_only or Path(name).suffix.lower() == ".mp4"
            for name in self.observed
        )
        counts.ready = len(sources)
        for name, stamp in sources:
            if self.stop_requested.is_set():
                break
            try:
                await asyncio.to_thread(settings.require_current, self.workspace_root)
                if Path(name).suffix.lower() == ".mp4":
                    managed_size, removed = await self._import_video(
                        settings, library_id, name, stamp
                    )
                    if managed_size is None:
                        counts.duplicates += 1
                    else:
                        counts.registered += 1
                        counts.source_bytes += stamp.size
                        counts.managed_bytes += managed_size
                    counts.removed += int(removed)
                    continue
                data = await asyncio.to_thread(read_source, settings, name, stamp)
                digest = hashlib.sha256(data).hexdigest()
                meal = False
                prepared = None
                if vision_budget:
                    async with await self.get_session() as session:
                        receipt = await session.get(
                            DocsAlbumImport, (library_id, digest)
                        )
                    if receipt is None:
                        prepared = await asyncio.to_thread(
                            prepare_album_media,
                            self.workspace_root,
                            library_id,
                            data,
                            webp=(settings.quality, settings.max_edge),
                        )
                        if prepared.mime_type.startswith("image/"):
                            vision_budget -= 1
                            try:
                                thumb = album_media_path(
                                    self.workspace_root,
                                    library_id,
                                    prepared.sha256,
                                    "thumb",
                                )
                                tags = await asyncio.wait_for(
                                    suggest_album_tags(
                                        self.vision_config,
                                        thumb,
                                        user_id=settings.owner_id,
                                        project_id=None,
                                    ),
                                    timeout=15,
                                )
                                meal = "食事" in tags
                                self._report_vision("available")
                            except Exception as exc:
                                vision_budget = 0
                                self._report_vision("unavailable")
                                logger.debug(
                                    "Docs album local vision deferred (%s)",
                                    type(exc).__name__,
                                )
                relative, managed_size = await self._register(
                    settings,
                    library_id,
                    name,
                    stamp,
                    data,
                    digest,
                    prepared=prepared,
                    meal=meal,
                )
                if managed_size is None:
                    counts.duplicates += 1
                else:
                    counts.registered += 1
                    counts.source_bytes += len(data)
                    counts.managed_bytes += managed_size
                if await self._retire(
                    settings, library_id, name, stamp, relative, digest
                ):
                    counts.removed += 1
            except OwnerUnavailable:
                self.observed.clear()
                self._report_state("owner_unavailable")
                break
            except AlbumMediaError:
                counts.invalid += 1
            except Exception as exc:
                counts.retry += 1
                # Exceptions from I/O, Pillow and SQL can contain paths or filenames.
                logger.debug("Docs album import deferred (%s)", type(exc).__name__)
        return counts

    async def run(self):
        while not self.stop_requested.is_set():
            try:
                counts = await self.scan_once()
                if counts.observed or counts.retry:
                    logger.info(
                        "Docs album import observed=%d ready=%d registered=%d duplicates=%d removed=%d "
                        "invalid=%d retry=%d source_bytes=%d managed_bytes=%d",
                        counts.observed,
                        counts.ready,
                        counts.registered,
                        counts.duplicates,
                        counts.removed,
                        counts.invalid,
                        counts.retry,
                        counts.source_bytes,
                        counts.managed_bytes,
                    )
            except Exception as exc:
                self.observed.clear()
                self._report_state("scan_failed")
                logger.debug("Docs album import scan deferred (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(
                    self.stop_requested.wait(), timeout=self.interval
                )
            except TimeoutError:
                continue

    async def stop(self, task):
        self.stop_requested.set()
        await task
