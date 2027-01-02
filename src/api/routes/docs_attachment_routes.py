"""Authenticated Docs attachment access."""
from __future__ import annotations

import hashlib
import logging
import os
import stat
from dataclasses import dataclass
import re
from pathlib import Path
from uuid import UUID, uuid4

from src.api.operations import Operations, Depends, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, func, or_, select
from starlette.concurrency import run_in_threadpool

from ...memory.models import (
    DocsLibrary, KnowledgeAttachment, KnowledgeNode, KnowledgeNodeShare,
    Project, ProjectKnowledgeRef, ProjectMember, Space, User,
)
from ...services.docs_media_storage import docs_media_root, is_docs_media
from ...services.managed_docs_policy import (
    MANAGED_DOCS_MAX_ANCESTOR_DEPTH, assert_managed_docs_tree_mutation_allowed,
)
from ...services.storage_roots import StorageError, assert_no_links, relative_parts
from ...services.docs_acl import _shared_nodes_cte, can_read_node, can_write_node, docs_readable_node_predicate
from ...services.clip_ingest_storage import ClipIngestStorage, ClipUploadError
from ...services.docs_attachment_cover_service import resolve_attachment_covers
from ...services.thumbnail_service import build_image_thumbnail, generate_video_frame


class AttachmentDeleteResponse(BaseModel):
    success: bool
    id: UUID
    node_id: UUID


def _delete_conflict() -> HTTPException:
    return HTTPException(409, "添付または所属先が変更されました。一覧を再取得してください。")


async def _lock_writable_node(session, node_id: UUID, user_id: UUID, verb: str = "削除") -> None:
    """Snapshot the ancestry and revalidate it and the ACL under REST row locks."""
    node = await session.get(KnowledgeNode, node_id)
    library = await session.get(DocsLibrary, node.docs_library_id) if node else None
    if not library or not await can_write_node(session, node, user_id, library=library):
        raise HTTPException(404, "Attachment not found")
    library_id, project_id = library.id, node.project_id
    parents = {}
    current = node
    while True:
        if (not current or current.docs_library_id != library_id or current.id in parents
                or len(parents) > MANAGED_DOCS_MAX_ANCESTOR_DEPTH):
            raise _delete_conflict()
        parents[current.id] = current.parent_id
        if current.parent_id is None:
            break
        current = await session.get(KnowledgeNode, current.parent_id)

    # Project before nodes, nodes in UUID order. A move or revoke must not leave
    # the preflight ORM identity map authoritative for the actual mutation.
    lock = {"with_for_update": True, "populate_existing": True}
    if project_id:
        project = await session.get(Project, project_id, **lock)
        if not project or project.deleted_at:
            raise HTTPException(404, "Attachment not found")
        if project.space_id and not await session.get(Space, project.space_id, **lock):
            raise HTTPException(404, "Attachment not found")
        if not await session.get(User, user_id, populate_existing=True, with_for_update={"read": True}):
            raise HTTPException(404, "Attachment not found")
        await session.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id, ProjectMember.user_id == user_id,
            ).execution_options(populate_existing=True).with_for_update()
        )
    locked = (await session.scalars(
        select(KnowledgeNode).where(KnowledgeNode.id.in_(list(parents))).order_by(KnowledgeNode.id)
        .execution_options(populate_existing=True).with_for_update()
    )).all()
    if len(locked) != len(parents):
        raise _delete_conflict()
    for row in locked:
        if (row.docs_library_id != library_id or row.parent_id != parents[row.id]
                or row.archived_at is not None):
            raise _delete_conflict()
    target = next(row for row in locked if row.id == node_id)
    if target.project_id != project_id:
        raise _delete_conflict()
    library = await session.get(DocsLibrary, library_id, **lock)
    if not project_id:
        await session.execute(
            select(KnowledgeNodeShare.id).where(
                KnowledgeNodeShare.node_id.in_(list(parents)), KnowledgeNodeShare.user_id == user_id,
            ).order_by(KnowledgeNodeShare.node_id).with_for_update()
        )
    if not library or not await can_write_node(session, target, user_id, library=library):
        raise HTTPException(404, "Attachment not found")
    try:
        await assert_managed_docs_tree_mutation_allowed(session, target, tool_name="docs_attachment_" + ("delete" if verb == "削除" else "attach"))
    except PermissionError as exc:
        raise HTTPException(409, f"管理対象の文書に添付を{verb}できません。") from exc
    key = (target.system_key or "").strip()
    if (target.app_id or key == "project_information_root" or key.startswith("project_information:")
            or any((row.display_props or {}).get("system_managed") is True
                   or (row.system_key or "").startswith("project_inbox") for row in locked)
            or await session.scalar(select(exists().where(Project.knowledge_node_id == node_id)))
            or await session.scalar(select(exists().where(
                ProjectKnowledgeRef.knowledge_node_id == node_id,
                ProjectKnowledgeRef.relation_type == "canonical",
            )))):
        raise HTTPException(409, f"管理対象の文書に添付を{verb}できません。")


@dataclass
class _Removal:
    path: Path
    key: str
    original: os.stat_result
    digest: str | None = None
    held: Path | None = None

    def verify(self, path: Path) -> None:
        info = assert_no_links(path).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not os.path.samestat(self.original, info)
                or (info.st_size, info.st_mtime_ns) != (self.original.st_size, self.original.st_mtime_ns)):
            raise _delete_conflict()

    def stage(self) -> None:
        self.verify(self.path)
        hold = self.path.with_name(f".deleting-{uuid4().hex}")
        if os.path.lexists(hold):
            raise _delete_conflict()
        self.path.rename(hold)
        self.held = hold
        self.verify(hold)
        if self.digest:
            with hold.open("rb") as stream:
                if not os.path.samestat(os.fstat(stream.fileno()), self.original):
                    raise _delete_conflict()
                if hashlib.file_digest(stream, "sha256").hexdigest() != self.digest:
                    raise _delete_conflict()
            self.verify(hold)

    def restore(self) -> None:
        if self.held is None:
            return
        self.verify(self.held)
        # POSIX rename overwrites a newly arrived file. link(2) and Windows
        # rename both fail atomically if the original name has been reused.
        if os.name == "nt":
            self.held.rename(self.path)
        else:
            os.link(self.held, self.path, follow_symlinks=False)
            self.held.unlink()
        self.held = None

    def finish(self) -> None:
        if self.held is not None:
            self.verify(self.held)
            self.held.unlink()
            self.held = None


def _removal(row: KnowledgeAttachment, workspace: Path) -> _Removal:
    try:
        if any(part in {".", ".."} for part in row.file_path.replace("\\", "/").split("/")):
            raise ValueError("non-canonical attachment path")
        storage = ClipIngestStorage(workspace, create_root=False)
        root = docs_media_root(storage.workspace_root) if is_docs_media(row.mime_type) else storage.workspace_root
        target = storage.resolve_attachment_path(row.file_path, mime_type=row.mime_type, node_id=row.node_id)
        key = target.relative_to(root.resolve(strict=True)).as_posix()
        parts = relative_parts(key)
        if (len(parts) < 4 or parts[:2] != ("_docs", "attachments")
                or parts[2].casefold() != str(row.node_id).casefold()):
            raise ValueError("not a managed attachment")
        info = assert_no_links(target).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("not an exclusive regular file")
        if row.size_bytes is not None and row.size_bytes != info.st_size:
            raise _delete_conflict()
        metadata = getattr(row, "attachment_metadata", None)
        digest = metadata.get("sha256") if isinstance(metadata, dict) else None
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest)):
            raise _delete_conflict()
        return _Removal(target, key, info, digest.lower() if digest else None)
    except (ClipUploadError, StorageError, OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(404, "添付ファイルの実体を確認できません。") from exc


async def _shared_path(session, row: KnowledgeAttachment, key: str) -> bool:
    # Narrow to the node namespace, not the referencing node: a legacy
    # absolute path on another row can still name this very same file.
    paths = await session.scalars(
        select(KnowledgeAttachment.file_path).where(
            KnowledgeAttachment.id != row.id,
            func.lower(KnowledgeAttachment.file_path).contains(str(row.node_id).lower()),
        )
    )
    suffix = "/" + key.casefold()
    for raw in paths:
        normalized = os.path.normpath(raw.strip().replace("\\", "/")).replace("\\", "/")
        if ("/" + normalized.casefold()).endswith(suffix):
            return True
    return False


class CoversRequest(BaseModel):
    node_ids: list[UUID] = Field(max_length=200)


class ForNodesRequest(BaseModel):
    node_ids: list[UUID] = Field(max_length=500)


class AttachUploadRequest(BaseModel):
    upload_id: UUID


_INLINE_MIME_TYPES = frozenset({
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp",
    "video/mp4", "video/webm", "video/quicktime", "application/pdf", "text/plain",
})


def _delivery_mime(raw: str | None) -> tuple[str, bool]:
    mime = (raw or "").split(";", 1)[0].strip().lower()
    if mime in _INLINE_MIME_TYPES or mime == "image/svg+xml" or re.fullmatch(r"audio/[a-z0-9!#$%&'*+.^_`|~-]+", mime):
        return mime, True
    return "application/octet-stream", False


def _serialize_attachment(row: KnowledgeAttachment) -> dict:
    from ...services.docs_browse.service import serialize_docs_attachment_fields

    return serialize_docs_attachment_fields(
        att_id=row.id,
        node_id=row.node_id,
        file_name=row.file_name,
        mime_type=row.mime_type,
        size_bytes=row.size_bytes,
        media_kind=row.media_kind,
        width=row.width,
        height=row.height,
        duration_ms=row.duration_ms,
        sort_order=row.sort_order,
        raw_metadata=row.attachment_metadata,
        created_at=row.created_at,
        stringify_ids=False,
    )


def _attachment_path(attachment: KnowledgeAttachment, root: Path) -> Path | None:
    try:
        return ClipIngestStorage(root, create_root=False).resolve_attachment_path(
            attachment.file_path, mime_type=attachment.mime_type, node_id=attachment.node_id,
        )
    except (ClipUploadError, OSError, ValueError):
        return None


def _thumbnail(path: Path, kind: str, cache: Path, width: int) -> tuple[bytes, str] | None:
    if cache.is_file() and cache.stat().st_mtime >= path.stat().st_mtime:
        data = cache.read_bytes()
        return data, "image/webp" if data[:4] == b"RIFF" else "image/jpeg"
    source = path
    video_frame = cache.with_name(f".{cache.stem}.{uuid4().hex}.jpg")
    if kind == "video":
        cache.parent.mkdir(parents=True, exist_ok=True)
        source = generate_video_frame(path, video_frame, width=width)
        if source is None:
            return None
    try:
        data, mime = build_image_thumbnail(source, width)
        cache.parent.mkdir(parents=True, exist_ok=True)
        # Concurrent requests must not expose partially written cache entries.
        import tempfile
        with tempfile.NamedTemporaryFile(dir=cache.parent, prefix=f".{cache.stem}.", delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(data)
        try:
            os.replace(temp_path, cache)
        finally:
            temp_path.unlink(missing_ok=True)
        return data, mime
    except (OSError, ValueError):
        return None
    finally:
        if kind == "video":
            video_frame.unlink(missing_ok=True)


def create_docs_attachment_router(get_db_manager, get_user_from_request, require_auth_dependency, workspace_root: Path) -> Operations:
    router = Operations(dependencies=[Depends(require_auth_dependency)])

    async def actor(request: Request) -> UUID:
        user = await get_user_from_request(request)
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="Not authenticated", headers={"X-Content-Type-Options": "nosniff"})
        return UUID(str(user["id"]))

    async def readable_node(session, node_id: UUID, user_id: UUID):
        node = await session.get(KnowledgeNode, node_id)
        library = await session.get(DocsLibrary, node.docs_library_id) if node else None
        if not node or not library or not await can_read_node(session, node, user_id, library=library):
            raise HTTPException(status_code=404, detail="Node not found", headers={"X-Content-Type-Options": "nosniff"})
        return node

    @router.post("/api/docs/attachments/covers")
    async def attachment_covers(body: CoversRequest, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            return {"covers": await resolve_attachment_covers(session, body.node_ids, user_id)}
        finally:
            await session.close()

    @router.post("/api/docs/attachments/for-nodes")
    async def attachments_for_nodes(body: ForNodesRequest, request: Request):
        """Attachments for many outline rows in one request.

        Only nodes the actor can read are returned (same set-based ACL
        predicate as attachment covers); unreadable or missing nodes are
        simply absent from the map.
        """
        from sqlalchemy import text as sa_text
        from ...services.docs_browse.visibility import Access, ProjectSnapshot
        from ...services.docs_consistency import is_postgres

        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            wanted = list(dict.fromkeys(body.node_ids))
            if not wanted:
                return {"attachments": {}}
            owns_snapshot = is_postgres(session) and not session.in_transaction()
            if owns_snapshot:
                await session.execute(
                    sa_text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                target_rows = (await session.execute(
                    select(KnowledgeNode.id, KnowledgeNode.docs_library_id).where(
                        KnowledgeNode.id.in_(wanted), KnowledgeNode.archived_at.is_(None),
                    )
                )).all()
                if not target_rows:
                    return {"attachments": {}}
                target_ids = [row[0] for row in target_rows]
                library_ids = {row[1] for row in target_rows}
                lib_rows = (await session.execute(
                    select(DocsLibrary.id, DocsLibrary.owner_user_id, DocsLibrary.library_type).where(
                        DocsLibrary.id.in_(library_ids)
                    )
                )).all()
                lib_meta = {row[0]: (row[1], row[2]) for row in lib_rows}
                snapshot = await ProjectSnapshot.resolve(session, user_id)
                acl_clauses = []
                for library_id in library_ids:
                    owner_id, lib_type = lib_meta.get(library_id, (None, None))
                    access = Access(
                        user_id,
                        library_id,
                        owner_id,
                        None,
                        snapshot,
                        owns_snapshot=True,
                        library_type=lib_type,
                    )
                    shared = (
                        None
                        if owner_id == user_id
                        else _shared_nodes_cte(
                            docs_library_id=library_id,
                            user_id=user_id,
                            name=f"for_nodes_shared_{library_id.hex}",
                        )
                    )
                    acl_clauses.append(
                        and_(
                            KnowledgeNode.docs_library_id == library_id,
                            access.readable_predicate(
                                KnowledgeNode, shared_nodes=shared
                            ),
                        )
                    )
                acl = or_(*acl_clauses)
            else:
                targets = list((await session.execute(select(KnowledgeNode).where(
                    KnowledgeNode.id.in_(wanted), KnowledgeNode.archived_at.is_(None),
                ))).scalars().all())
                if not targets:
                    return {"attachments": {}}
                target_ids = [node.id for node in targets]
                acl = or_(*(and_(KnowledgeNode.docs_library_id == library_id,
                                 docs_readable_node_predicate(
                                     docs_library_id=library_id, user_id=user_id,
                                     shared_nodes=_shared_nodes_cte(
                                         docs_library_id=library_id, user_id=user_id,
                                         name=f"for_nodes_shared_{library_id.hex}")))
                            for library_id in {node.docs_library_id for node in targets}))
            readable = set((await session.execute(select(KnowledgeNode.id).where(
                KnowledgeNode.id.in_(target_ids),
                KnowledgeNode.archived_at.is_(None), acl,
            ))).scalars().all())
            result: dict[str, list[dict]] = {str(node_id): [] for node_id in wanted if node_id in readable}
            if readable:
                rows = (await session.execute(
                    select(KnowledgeAttachment).where(KnowledgeAttachment.node_id.in_(readable))
                    .order_by(KnowledgeAttachment.node_id,
                              KnowledgeAttachment.sort_order.asc().nulls_last(),
                              KnowledgeAttachment.created_at.asc(), KnowledgeAttachment.id.asc())
                )).scalars().all()
                for row in rows:
                    result[str(row.node_id)].append(_serialize_attachment(row))
            return {"attachments": result}
        finally:
            await session.close()

    @router.post("/api/docs/nodes/{node_id}/attachments")
    async def attach_upload(node_id: UUID, body: AttachUploadRequest, request: Request):
        """Attach one staged upload (POST /api/docs/ingest/uploads) to a node."""
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            await _lock_writable_node(session, node_id, user_id, verb="追加")
            storage = ClipIngestStorage(Path(workspace_root), create_root=False)
            try:
                upload = await run_in_threadpool(storage.resolve_upload, user_id, body.upload_id)
            except ClipUploadError as exc:
                raise HTTPException(400, "添付ファイルの準備を確認できません。もう一度貼り付けてください。") from exc
            # Idempotent retry: the same upload already attached to this node.
            existing = (await session.execute(
                select(KnowledgeAttachment).where(
                    KnowledgeAttachment.node_id == node_id,
                    KnowledgeAttachment.attachment_metadata["upload_id"].as_string() == str(body.upload_id),
                )
            )).scalars().first()
            if existing is not None:
                await session.commit()
                return {"attachment": _serialize_attachment(existing)}
            try:
                destination = await run_in_threadpool(storage.promote, user_id, upload, node_id)
            except ClipUploadError as exc:
                raise HTTPException(400, "添付ファイルを保存できませんでした。") from exc
            mime = str(upload.mime_type or "")
            kind = "image" if mime.startswith("image/") else "video" if mime.startswith("video/") else "file"
            next_order = await session.scalar(
                select(func.coalesce(func.max(KnowledgeAttachment.sort_order), -1) + 1)
                .where(KnowledgeAttachment.node_id == node_id))
            row = KnowledgeAttachment(
                node_id=node_id,
                file_name=upload.file_name,
                file_path=storage.to_workspace_relative(destination),
                mime_type=mime,
                size_bytes=upload.size_bytes,
                sort_order=float(next_order or 0),
                media_kind=kind,
                attachment_metadata={"source": "inline_attach", "sha256": upload.sha256,
                                     "upload_id": str(upload.upload_id)},
                created_by=user_id,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return {"attachment": _serialize_attachment(row)}
        except BaseException:
            await session.rollback()
            raise
        finally:
            await session.close()

    @router.get("/api/docs/nodes/{node_id}/attachments")
    async def list_attachments(node_id: UUID, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            await readable_node(session, node_id, user_id)
            rows = (await session.execute(
                select(KnowledgeAttachment).where(KnowledgeAttachment.node_id == node_id)
                .order_by(KnowledgeAttachment.sort_order.asc().nulls_last(), KnowledgeAttachment.created_at.asc(), KnowledgeAttachment.id.asc())
            )).scalars().all()
            return {"attachments": [_serialize_attachment(row) for row in rows]}
        finally:
            await session.close()

    @router.get("/api/docs/attachments/{attachment_id}")
    async def get_attachment(attachment_id: UUID, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            attachment = await session.get(KnowledgeAttachment, attachment_id)
            if not attachment:
                raise HTTPException(status_code=404, detail="Attachment not found", headers={"X-Content-Type-Options": "nosniff"})
            await readable_node(session, attachment.node_id, user_id)
            path = _attachment_path(attachment, Path(workspace_root))
            if path is None:
                raise HTTPException(status_code=404, detail="Attachment not found", headers={"X-Content-Type-Options": "nosniff"})
            mime, inline = _delivery_mime(attachment.mime_type)
            headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
            if mime.lower() == "image/svg+xml":
                headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'"
            return FileResponse(path, media_type=mime, headers=headers, filename=attachment.file_name, content_disposition_type="inline" if inline else "attachment")
        finally:
            await session.close()

    @router.delete("/api/docs/attachments/{attachment_id}", response_model=AttachmentDeleteResponse)
    async def delete_attachment(attachment_id: UUID, node_id: UUID, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        removal = None
        try:
            initial = await session.get(KnowledgeAttachment, attachment_id)
            if not initial or initial.node_id != node_id:
                raise HTTPException(404, "Attachment not found")
            expected = (initial.file_path, initial.mime_type, initial.size_bytes)
            await _lock_writable_node(session, node_id, user_id)
            row = await session.get(KnowledgeAttachment, attachment_id, with_for_update=True, populate_existing=True)
            if not row or row.node_id != node_id or (row.file_path, row.mime_type, row.size_bytes) != expected:
                raise _delete_conflict()
            removal = await run_in_threadpool(_removal, row, Path(workspace_root))
            if not await _shared_path(session, row, removal.key):
                await run_in_threadpool(removal.stage)
            await session.delete(row)
            await session.commit()
        except BaseException as exc:
            try:
                if removal and removal.held is not None:
                    try:
                        await run_in_threadpool(removal.restore)
                    except Exception as restore_error:
                        logging.getLogger(__name__).exception("Docs attachment retained for recovery: %s", removal.held)
                        raise HTTPException(500, "添付を元の場所に復元できません。退避ファイルを保全しました。") from restore_error
            finally:
                await session.rollback()
            if isinstance(exc, (OSError, StorageError)):
                raise HTTPException(409, "添付ファイルを退避できません。") from exc
            if isinstance(exc, Exception) and not isinstance(exc, HTTPException):
                logging.getLogger(__name__).exception("Docs attachment deletion failed: %s", attachment_id)
                raise HTTPException(500, "添付ファイルを削除できません。") from exc
            raise
        finally:
            await session.close()
        if removal.held is not None:
            try:
                await run_in_threadpool(removal.finish)
            except Exception:
                logging.getLogger(__name__).exception("Committed Docs attachment cleanup pending: %s", removal.held)
        return {"success": True, "id": attachment_id, "node_id": node_id}

    @router.get("/api/docs/attachments/{attachment_id}/thumbnail")
    async def thumbnail(attachment_id: UUID, request: Request, w: int = Query(320, ge=64, le=1024)):
        user = await get_user_from_request(request)
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="Not authenticated")
        session = await get_db_manager().get_session()
        try:
            attachment = await session.get(KnowledgeAttachment, attachment_id)
            node = await session.get(KnowledgeNode, attachment.node_id) if attachment else None
            library = await session.get(DocsLibrary, node.docs_library_id) if node else None
            if not attachment or not node or not library or not await can_read_node(session, node, UUID(str(user["id"])), library=library):
                raise HTTPException(status_code=404, detail="Attachment not found")
            mime = (attachment.mime_type or "").lower()
            kind = "image" if mime.startswith("image/") else "video" if mime.startswith("video/") else "file"
            if kind == "file":
                raise HTTPException(status_code=404, detail="Thumbnail unavailable")
            path = _attachment_path(attachment, Path(workspace_root))
            if path is None:
                raise HTTPException(status_code=404, detail="Attachment not found")
            cache = Path("cache/docs_thumbnails") / f"{attachment_id}_{w}.webp"
            result = await run_in_threadpool(_thumbnail, path, kind, cache, w)
            if result is None:
                raise HTTPException(status_code=404, detail="Thumbnail unavailable")
            data, media_type = result
            return Response(data, media_type=media_type, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
        finally:
            await session.close()

    return router
