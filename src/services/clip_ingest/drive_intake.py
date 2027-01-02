"""Read-only Drive document intake into the existing personal document archive.

``DriveDocumentSource`` is deliberately unable to change Drive. Moving a file to
the Drive trash is a separate, later gate (``google_drive_document_service``)
that starts from what this intake stored and re-read.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import select
from starlette.datastructures import Headers, UploadFile

from ...memory.models.knowledge import KnowledgeAttachment, KnowledgeNode
from ..clip_ingest_storage import ClipIngestStorage, ClipUpload
from ..docs_acl import can_read_node
from ..docs_ingest_service import DocsIngestService
from .lossless_image import stored_pixel_digest
from .models import ClipIngestError
from .private_documents import (
    DriveSourceIdentity,
    Extraction,
    archive_scope,
    document_digest,
    extract_deadline_proposals,
    pdf_page_content_hashes,
    verify_preserved_original,
)
from .writer import ClipIngestConflict

SUPPORTED_DRIVE_MIMES = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/heic",
        "image/heif",
        "image/tiff",
        "image/avif",
        "image/bmp",
        "image/gif",
    }
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_NOTE_LENGTH = 16_384


async def _never_called_llm(_prompt: str) -> str:
    raise AssertionError("Personal document Drive intake must not call the general clip LLM")


@dataclass(frozen=True)
class DrivePageSpec:
    """Read-only metadata for one page of a Drive scan document."""

    page_index: int
    file_name: str
    mime_type: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class DriveDocumentEntry:
    """Read-only snapshot of one Drive document revision in a selected folder."""

    owner_id: UUID
    folder_id: str
    file_id: str
    revision: str
    pages: tuple[DrivePageSpec, ...]
    trashed: bool = False
    note: str = ""


class DriveDocumentSource(Protocol):
    """Strictly read-only contract for a Drive scan folder connector.

    No trash, delete, move, or update operations exist on this protocol.
    """

    async def list_documents(
        self, *, owner_id: UUID, folder_id: str
    ) -> tuple[DriveDocumentEntry, ...]: ...

    async def inspect_document(
        self, *, owner_id: UUID, folder_id: str, file_id: str
    ) -> DriveDocumentEntry: ...

    async def download_page(
        self,
        *,
        owner_id: UUID,
        folder_id: str,
        file_id: str,
        revision: str,
        page_index: int,
    ) -> bytes: ...


@dataclass(frozen=True)
class DriveIntakeResult:
    """Verified outcome of one Drive document revision intake."""

    action: str
    replayed: bool
    topic_node_id: UUID
    target_node_id: UUID
    folder_id: str
    file_id: str
    revision: str
    document_sha256: str
    attachments: tuple[dict[str, Any], ...]
    preservation: tuple[dict[str, Any], ...]
    ocr_coverage: tuple[dict[str, Any], ...]
    deadline_proposals: tuple[dict[str, Any], ...] = ()


def _validate_entry(
    entry: DriveDocumentEntry,
    *,
    owner_id: UUID,
    folder_id: str,
    file_id: str,
    max_files: int,
    max_upload_bytes: int,
) -> None:
    if (
        entry.owner_id != owner_id
        or entry.folder_id != folder_id
        or entry.file_id != file_id
        or entry.trashed
    ):
        raise ClipIngestError("Drive書類の所有者・フォルダ・状態が一致しません")
    if not entry.pages:
        raise ClipIngestError("Drive書類にページが含まれていません")
    if len(entry.pages) > max_files:
        raise ClipIngestError(f"一度に取り込めるページ数は{max_files}件までです")
    if len(entry.note) > _MAX_NOTE_LENGTH or any(
        ord(ch) < 32 and ch not in {"\n", "\r", "\t"} or ord(ch) == 127 for ch in entry.note
    ):
        raise ClipIngestError("Drive書類のメモが不正です")
    for expected_index, spec in enumerate(entry.pages, 1):
        if spec.page_index != expected_index:
            raise ClipIngestError("Drive書類のページ順序が連続していません")
        if spec.mime_type not in SUPPORTED_DRIVE_MIMES:
            raise ClipIngestError(f"未対応のDrive書類形式です: {spec.mime_type}")
        if (
            spec.size_bytes <= 0
            or spec.size_bytes > max_upload_bytes
            or not _SHA256_RE.fullmatch(spec.sha256.lower())
        ):
            raise ClipIngestError("Drive書類のページメタデータが不正です")


def verify_stored_page(
    path: Path,
    metadata: dict[str, Any],
    *,
    size_bytes: int,
    mime_type: str,
    original_sha256: str,
    original_size: int,
    original_mime: str,
    expected_pdf_page_hashes: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Re-read one stored page and prove it still represents the original file."""

    lossless = metadata.get("lossless")
    if not isinstance(lossless, dict):
        return verify_preserved_original(
            path,
            expected_sha256=original_sha256,
            expected_size=original_size,
            mime_type=original_mime,
            expected_pdf_page_hashes=expected_pdf_page_hashes,
        )
    if (
        lossless.get("original_sha256") != original_sha256.lower()
        or lossless.get("original_size_bytes") != original_size
    ):
        raise ClipIngestError("個人書類の可逆変換元が一致しません")
    verified = verify_preserved_original(
        path, expected_sha256=str(metadata.get("sha256") or ""), expected_size=size_bytes, mime_type=mime_type
    )
    if stored_pixel_digest(path) != lossless.get("pixel_sha256"):
        raise ClipIngestError("個人書類の可逆変換画像の画素が一致しません")
    return {**verified, "lossless_verified": True, "original_sha256": original_sha256.lower()}


def _extractions_from_evidence(
    evidence_map: dict[str, dict[str, Any]], upload_ids: list[str]
) -> list[Extraction]:
    # Fail closed: every expected page must be present in evidence_map.
    return [Extraction.from_evidence_dict(evidence_map.get(uid)) for uid in upload_ids]


class DriveDocumentIntakeService:
    """Connects a read-only Drive document source to the existing personal document pipeline."""

    def __init__(
        self,
        *,
        session_factory: Any,
        storage: ClipIngestStorage,
        config: Any = None,
    ) -> None:
        self.session_factory = session_factory
        self.storage = storage
        self.config = config

    async def _stage_entry_pages(
        self,
        *,
        owner_id: UUID,
        entry: DriveDocumentEntry,
        source: DriveDocumentSource,
    ) -> tuple[list[ClipUpload], dict[int, tuple[str, ...] | None]]:
        staged: list[ClipUpload] = []
        expected_pdf_hashes: dict[int, tuple[str, ...] | None] = {}
        try:
            for spec in entry.pages:
                raw = await source.download_page(
                    owner_id=owner_id,
                    folder_id=entry.folder_id,
                    file_id=entry.file_id,
                    revision=entry.revision,
                    page_index=spec.page_index,
                )
                actual_sha = hashlib.sha256(raw).hexdigest()
                if len(raw) != spec.size_bytes or actual_sha != spec.sha256.lower():
                    raise ClipIngestError("Driveからの転送内容がチェックサムと一致しません")
                if spec.mime_type == "application/pdf":
                    expected_pdf_hashes[spec.page_index] = await asyncio.to_thread(
                        pdf_page_content_hashes, raw
                    )
                upload_file = UploadFile(
                    file=io.BytesIO(raw),
                    filename=spec.file_name,
                    headers=Headers({"content-type": spec.mime_type}),
                )
                staged.append(await self.storage.stage_upload(owner_id, upload_file))
            return staged, expected_pdf_hashes
        except BaseException:
            if staged:
                await self.storage.cleanup_uploads(owner_id, [item.upload_id for item in staged])
            raise

    async def _verify_topic_attachments(
        self,
        session: Any,
        *,
        owner_id: UUID,
        topic_id: UUID,
        entry: DriveDocumentEntry,
        expected_doc_sha256: str,
        expected_pdf_hashes: dict[int, tuple[str, ...] | None],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        topic = await session.get(KnowledgeNode, topic_id)
        if topic is None or not await can_read_node(session, topic, owner_id):
            raise ClipIngestError("保存された個人書類を本人権限で確認できません")
        child_nodes = (
            await session.execute(
                select(KnowledgeNode)
                .where(
                    KnowledgeNode.parent_id == topic.id,
                    KnowledgeNode.archived_at.is_(None),
                )
                .order_by(KnowledgeNode.sort_order.asc(), KnowledgeNode.id.asc())
            )
        ).scalars().all()
        child_ids = [child.id for child in child_nodes]
        att_by_node: dict[UUID, KnowledgeAttachment] = {}
        if child_ids:
            rows = (
                await session.execute(
                    select(KnowledgeAttachment)
                    .where(KnowledgeAttachment.node_id.in_(child_ids))
                    .order_by(KnowledgeAttachment.sort_order.asc(), KnowledgeAttachment.id.asc())
                )
            ).scalars().all()
            for row in rows:
                att_by_node.setdefault(row.node_id, row)
        page_attachments = [att_by_node[cid] for cid in child_ids if cid in att_by_node]
        if len(page_attachments) != len(entry.pages):
            raise ClipIngestError("保存された個人書類のページ数が一致しません")

        preservation_records: list[dict[str, Any]] = []
        ocr_coverage_records: list[dict[str, Any]] = []
        attachment_summaries: list[dict[str, Any]] = []
        for expected_spec, att in zip(entry.pages, page_attachments):
            meta = dict(att.attachment_metadata or {})
            if meta.get("page_index") != expected_spec.page_index:
                raise ClipIngestError("保存された個人書類のページ順序が一致しません")
            if meta.get("page_count") != len(entry.pages):
                raise ClipIngestError("保存された個人書類の総ページ数が一致しません")
            if meta.get("document_sha256") != expected_doc_sha256:
                raise ClipIngestError("保存された個人書類の全体ハッシュが一致しません")
            stored_path = self.storage.resolve_attachment_path(
                att.file_path, mime_type=att.mime_type, node_id=att.node_id
            )
            verified = await asyncio.to_thread(
                verify_stored_page,
                stored_path,
                meta,
                size_bytes=att.size_bytes,
                mime_type=att.mime_type,
                original_sha256=expected_spec.sha256,
                original_size=expected_spec.size_bytes,
                original_mime=expected_spec.mime_type,
                expected_pdf_page_hashes=expected_pdf_hashes.get(expected_spec.page_index),
            )
            verified["page_index"] = expected_spec.page_index
            verified["page_count"] = len(entry.pages)
            preservation_records.append(verified)
            ocr_coverage_records.append(dict(meta.get("ocr_coverage") or {}))
            attachment_summaries.append(
                {
                    "attachment_id": str(att.id),
                    "node_id": str(att.node_id),
                    "file_name": att.file_name,
                    "mime_type": att.mime_type,
                    "size_bytes": att.size_bytes,
                    "sha256": meta.get("sha256"),
                    "page_index": meta.get("page_index"),
                    "page_count": meta.get("page_count"),
                    "source_channel": meta.get("source_channel"),
                    "received_channels": list(
                        meta.get("received_channels")
                        or ([meta["source_channel"]] if meta.get("source_channel") else [])
                    ),
                    "source_file_id": meta.get("source_file_id"),
                    "source_revision": meta.get("source_revision"),
                }
            )
        return preservation_records, ocr_coverage_records, attachment_summaries

    async def ingest_document(
        self,
        *,
        owner_id: UUID,
        folder_id: str,
        file_id: str,
        target_node_id: UUID,
        source: DriveDocumentSource,
        skip_image_recognition: bool = False,
        today: date | None = None,
    ) -> DriveIntakeResult:
        # 1. Verify owner-only personal Docs archive boundary BEFORE touching Drive.
        async with self.session_factory() as preflight_session:
            scope = await archive_scope(
                preflight_session, user_id=owner_id, target_node_id=target_node_id
            )
            if scope is None or scope.record_id is not None:
                raise ClipIngestError("個人書類の保存先を確認できません")

        # 2. Read-only Drive inspection and identity/bounds validation.
        entry = await source.inspect_document(
            owner_id=owner_id, folder_id=folder_id, file_id=file_id
        )
        _validate_entry(
            entry,
            owner_id=owner_id,
            folder_id=folder_id,
            file_id=file_id,
            max_files=self.storage.max_files,
            max_upload_bytes=self.storage.max_upload_bytes,
        )
        source_identity = DriveSourceIdentity(
            folder_id=entry.folder_id,
            file_id=entry.file_id,
            revision=entry.revision,
        )

        # 3. Download pages in declared order, verify transfer SHA-256, and stage.
        staged, expected_pdf_hashes = await self._stage_entry_pages(
            owner_id=owner_id, entry=entry, source=source
        )
        try:
            # 4. Re-inspect Drive snapshot to detect mid-download revision/folder/trash changes.
            latest = await source.inspect_document(
                owner_id=owner_id, folder_id=folder_id, file_id=file_id
            )
            if latest != entry:
                raise ClipIngestError("Drive上の書類が転送中に変更されました")

            expected_doc_sha256 = document_digest(
                [{"sha256": item.sha256} for item in staged]
            )
            upload_ids = [item.upload_id for item in staged]

            # 5. Prepare without holding a write transaction open across OCR/vision I/O.
            async def prepare_once():
                prep_service = DocsIngestService(
                    session=None,
                    plan_session_factory=self.session_factory,
                    storage=self.storage,
                    config=self.config,
                )
                return await prep_service.prepare(
                    user_id=owner_id,
                    source=entry.note,
                    plan_llm=_never_called_llm,
                    upload_ids=upload_ids,
                    target_node_id=target_node_id,
                    skip_image_recognition=skip_image_recognition,
                    require_private_document=True,
                    source_identity=source_identity,
                )

            prepared = await prepare_once()

            # 6. Short write transaction: finalize, re-read verify every page in order, commit.
            result = None
            for attempt in range(2):
                async with self.session_factory() as session:
                    promoted_paths: list[Path] = []
                    committed = False
                    try:
                        write_service = DocsIngestService(
                            session=session,
                            storage=self.storage,
                            config=self.config,
                        )
                        result = await write_service.finalize(user_id=owner_id, prepared=prepared)
                        promoted_paths = list(
                            getattr(result, "_clip_ingest_promoted_paths", ()) or ()
                        )
                        topic_id = UUID(result.open_node_id)
                        (
                            preservation_records,
                            ocr_coverage_records,
                            attachment_summaries,
                        ) = await self._verify_topic_attachments(
                            session,
                            owner_id=owner_id,
                            topic_id=topic_id,
                            entry=entry,
                            expected_doc_sha256=expected_doc_sha256,
                            expected_pdf_hashes=expected_pdf_hashes,
                        )
                        await session.commit()
                        committed = True
                        break
                    except ClipIngestConflict:
                        try:
                            await session.rollback()
                        finally:
                            if not committed and promoted_paths:
                                self.storage.cleanup_promoted(promoted_paths)
                        if attempt == 0 and prepared.clip.write_plan.allow_conflict_retry:
                            prepared = await prepare_once()
                            prepared.clip.write_plan.allow_conflict_retry = False
                            continue
                        raise
                    except BaseException:
                        try:
                            await session.rollback()
                        finally:
                            if not committed and promoted_paths:
                                self.storage.cleanup_promoted(promoted_paths)
                        raise
            assert result is not None
        finally:
            if staged:
                await self.storage.cleanup_uploads(owner_id, [item.upload_id for item in staged])

        # 7. Build read-only deadline/recheck proposals strictly from complete OCR reads.
        # Human acceptance into PersonalDraftService stays at the authenticated HTTP boundary.
        replayed = result.action == "duplicate_skip"
        deadline_proposals: list[dict[str, Any]] = []
        if not replayed:
            extractions = _extractions_from_evidence(
                prepared.clip.write_plan.evidence, upload_ids
            )
            deadline_proposals = extract_deadline_proposals(
                extractions, topic_id=topic_id, today=today
            )

        return DriveIntakeResult(
            action=result.action,
            replayed=replayed,
            topic_node_id=topic_id,
            target_node_id=UUID(result.target_id),
            folder_id=entry.folder_id,
            file_id=entry.file_id,
            revision=entry.revision,
            document_sha256=expected_doc_sha256,
            attachments=tuple(attachment_summaries),
            preservation=tuple(preservation_records),
            ocr_coverage=tuple(ocr_coverage_records),
            deadline_proposals=tuple(deadline_proposals),
        )
