"""Store private contact image shares. The writer owns its database transaction."""
from __future__ import annotations

import hashlib
import os
import stat
import uuid
from datetime import timezone
from pathlib import Path
from datetime import timezone

from sqlalchemy import select, text
from starlette.concurrency import run_in_threadpool

from ..memory.models import ContactMediaAsset, ContactMediaShare, DocsLibrary, KnowledgeNode, KnowledgeNodeSupertag, KnowledgeSupertag
from ..llm.generation_cancellation import raise_if_generation_mutation_blocked
from .docs_acl import can_write_node
from .docs_media_storage import docs_media_root
from .image_validation import ImageValidationError as ContactMediaError, prepare_image
from .storage_roots import StorageError, relative_parts

MAX_BYTES = 20 * 1024 * 1024


def _safe_path(root: Path, relative: str, *, create_parent: bool = False) -> Path:
    try:
        root = docs_media_root(root)
    except ValueError as exc:
        raise ContactMediaError("Invalid media root") from exc
    root_info = root.lstat()
    if stat.S_ISLNK(root_info.st_mode) or getattr(root_info, "st_file_attributes", 0) & 0x400 or not stat.S_ISDIR(root_info.st_mode):
        raise ContactMediaError("Invalid workspace root")
    try:
        parts = relative_parts(relative.replace("\\", "/"))
    except StorageError as exc:
        raise ContactMediaError("Invalid storage path") from exc
    if len(parts) != 4 or parts[:3] != ("_docs", "attachments", "contact-media") or any(p in (".", "..") for p in parts):
        raise ContactMediaError("Invalid storage path")
    path = root
    for part in parts[:-1]:
        path = path / part
        if create_parent:
            path.mkdir(exist_ok=True)
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400 or not stat.S_ISDIR(info.st_mode):
            raise ContactMediaError("Invalid storage directory")
    target = root.joinpath(*parts)
    try:
        info = target.lstat()
    except FileNotFoundError:
        pass
    else:
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400 or not stat.S_ISREG(info.st_mode):
            raise ContactMediaError("Invalid storage file")
    return target


def serialize_share(share, asset):
    return {"id": str(share.id), "node_id": str(share.node_id), "asset_id": str(asset.id),
            "original_sha256": asset.original_sha256, "stored_sha256": asset.stored_sha256,
            "mime_type": asset.mime_type, "size_bytes": asset.size_bytes, "width": asset.width, "height": asset.height,
            "shared_by": str(share.shared_by) if share.shared_by else None,
            "recorded_by": str(share.shared_by) if share.shared_by else None,
            "shared_at": share.shared_at.replace(tzinfo=timezone.utc).isoformat() if share.shared_at else None,
            "created_at": share.created_at.replace(tzinfo=timezone.utc).isoformat(),
            "source_url": share.source_url, "message": share.message, "note": share.note,
            "source_conversation_id": share.source_conversation_id, "source_message_id": share.source_message_id,
            "source_attachment_index": share.source_attachment_index,
            "file_url": f"/api/docs/contact-media/{share.id}/file"}


async def is_contact_node(session, node):
    return bool(await session.scalar(select(KnowledgeNodeSupertag.node_id).join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id).where(KnowledgeNodeSupertag.node_id == node.id, KnowledgeSupertag.system_key == "contact", KnowledgeSupertag.docs_library_id == node.docs_library_id)))


async def save_contact_media(session, workspace_root, node_id, actor_id, data, *, shared_at=None, source_url=None, message=None, note=None, preserve_original=False, source_conversation_id=None, source_message_id=None, source_attachment_index=None):
    """Save one share, committing or rolling back the supplied dedicated session."""
    created_path = None
    committing = False
    try:
        node = await session.get(KnowledgeNode, node_id)
        library = await session.get(DocsLibrary, node.docs_library_id) if node else None
        if not node or not library or library.library_type != "personal" or node.project_id is not None or not await can_write_node(session, node, actor_id, library=library):
            raise PermissionError("Node not found")
        if not await is_contact_node(session, node):
            raise ContactMediaError("Node is not a contact")
        if source_message_id is not None and source_attachment_index is not None:
            if session.bind.dialect.name == "postgresql":
                source_key = f"contact-source:{node.id}:{actor_id}:{source_message_id}:{source_attachment_index}"
                lock = int.from_bytes(hashlib.sha256(source_key.encode()).digest()[:8], "big", signed=True)
                await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
            prior = await session.scalar(select(ContactMediaShare).where(ContactMediaShare.node_id == node.id, ContactMediaShare.shared_by == actor_id, ContactMediaShare.source_message_id == str(source_message_id), ContactMediaShare.source_attachment_index == source_attachment_index))
            if prior is not None:
                prior_asset = await session.get(ContactMediaAsset, prior.asset_id)
                result = serialize_share(prior, prior_asset)
                await session.commit()
                return result
        stored, mime, width, height = await run_in_threadpool(prepare_image, data, preserve_original)
        original_hash = hashlib.sha256(data).hexdigest()
        if session.bind.dialect.name == "postgresql":
            lock = int.from_bytes(hashlib.sha256((str(library.id) + original_hash + str(bool(preserve_original))).encode()).digest()[:8], "big", signed=True)
            await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
        asset = await session.scalar(select(ContactMediaAsset).where(ContactMediaAsset.docs_library_id == library.id, ContactMediaAsset.original_sha256 == original_hash, ContactMediaAsset.preserve_original == int(bool(preserve_original))))
        if asset is None:
            asset_id = uuid.uuid4()
            relative = f"_docs/attachments/contact-media/{asset_id.hex}"
            target = await run_in_threadpool(_safe_path, Path(workspace_root), relative, create_parent=True)
            def write_file():
                with target.open("xb") as f:
                    try:
                        f.write(stored)
                    except BaseException:
                        f.close()
                        if _safe_path(Path(workspace_root), relative) == target:
                            target.unlink(missing_ok=True)
                        raise
            await run_in_threadpool(write_file)
            created_path = target
            asset = ContactMediaAsset(id=asset_id, docs_library_id=library.id, original_sha256=original_hash,
                stored_sha256=hashlib.sha256(stored).hexdigest(), preserve_original=int(bool(preserve_original)),
                file_path=relative, mime_type=mime, size_bytes=len(stored), width=width, height=height)
            session.add(asset)
            await session.flush()
        else:
            existing = await run_in_threadpool(_safe_path, Path(workspace_root), asset.file_path)
            def file_matches():
                return existing.is_file() and hashlib.sha256(existing.read_bytes()).hexdigest() == asset.stored_sha256
            if not await run_in_threadpool(file_matches):
                raise ContactMediaError("Stored image is unavailable")
        if shared_at and shared_at.tzinfo:
            shared_at = shared_at.astimezone(timezone.utc).replace(tzinfo=None)
        share = ContactMediaShare(id=uuid.uuid4(), asset_id=asset.id, node_id=node.id, shared_by=actor_id,
                                  shared_at=shared_at, source_url=source_url, message=message, note=note,
                                  source_conversation_id=str(source_conversation_id) if source_conversation_id is not None else None,
                                  source_message_id=str(source_message_id) if source_message_id is not None else None,
                                  source_attachment_index=source_attachment_index)
        session.add(share)
        await session.flush()
        result = serialize_share(share, asset)
        raise_if_generation_mutation_blocked()
        committing = True
        await session.commit()
        return result
    except BaseException:
        await session.rollback()
        # A failed commit may nevertheless have reached the server. Keep its
        # uniquely named file for later GC instead of breaking a committed row.
        if created_path is not None and not committing:
            try:
                if _safe_path(Path(workspace_root), relative) == created_path:
                    created_path.unlink(missing_ok=True)
            except (OSError, ContactMediaError):
                pass
        raise
