"""Scan-folder intake from Google Drive into the owner's personal documents.

The owner authorizes a separate connection (never the health one), picks one
folder and turns intake on. Files already in the folder at that moment are
recorded as excluded and are never read or trashed. Every later file is one
document, keyed by Drive file ID and content revision; notification batches or
identical first pages never join two files.

Trash is optional, recoverable and last: the stored copy is re-read, the exact
Drive revision is matched, and the move is sent with ``If-Match`` so Drive
itself rejects a concurrent change. Drive API v3 has no such precondition, so
that single write uses v2, and only after v2 has just proven on the same file
that it enforces preconditions. Permanent deletion is not implemented.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, or_, select

from ..memory.models.knowledge import DocsClipIngestKey, DocsLibrary, KnowledgeAttachment, KnowledgeNode
from ..memory.models.personal_document_intake import GoogleDriveDocumentConnection as Connection
from ..memory.models.personal_document_intake import GoogleDriveDocumentReceipt as Receipt
from .clip_ingest.drive_intake import (
    SUPPORTED_DRIVE_MIMES, DriveDocumentEntry, DriveDocumentIntakeService, DrivePageSpec, verify_stored_page,
)
from .clip_ingest.models import ClipIngestError
from .clip_ingest.private_documents import (
    ARCHIVE_KEY, DRIVE_REV_KEY_TYPE, DriveSourceIdentity, drive_revision_digest,
)
from .clip_ingest_storage import ClipIngestStorage, ClipUploadError
from .docs_acl import can_read_node
from .google_drive_oauth import (
    DRIVE_URL, FOLDER_MIME, SCOPE_READONLY, DriveError, GoogleDriveConnector, valid_drive_id,
)

logger = logging.getLogger(__name__)

STATE_PREFIX = "document-drive."
# Trashing a file another app created needs full Drive access; drive.file only
# covers files this app created or the owner picked one by one.
SCOPE_TRASH = "https://www.googleapis.com/auth/drive"
DRIVE_V2_URL = "https://www.googleapis.com/drive/v2"
SYNC_INTERVAL = timedelta(minutes=15)
MAX_IMPORTS = 20
MAX_ATTEMPTS = 5
MAX_FOLDER_CHOICES = 100
_FILE_FIELDS = "id,name,mimeType,headRevisionId,size,sha256Checksum,ownedByMe,trashed,parents,createdTime"
_V2_FIELDS = ("id,etag,headRevisionId,sha256Checksum,fileSize,ownedByMe,parents(id),"
              "labels(trashed),capabilities(canTrash)")
_PROBE_ETAG = '"aoitalk-precondition-probe"'
_MESSAGES = {
    "reauthorization_required": "Driveの接続が失効しました。もう一度接続してください。",
    "drive_permission_or_api_disabled": "Driveの権限またはAPI設定を確認してください。",
    "drive_unavailable": "Driveに接続できませんでした。",
    "drive_download_failed": "Driveからダウンロードできませんでした。",
    "file_too_large": "ファイルが大きすぎるため取り込めません。",
    "drive_file_changed": "取り込み中にDrive側で変更または移動されました。",
    "unsupported_type": "写真・PDF以外のファイルです。",
}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _revision(item: dict[str, Any]) -> str:
    value = item.get("headRevisionId")
    return value if isinstance(value, str) and 0 < len(value) <= 255 else ""


def _created_time(item: dict[str, Any]) -> datetime | None:
    """Drive's createdTime in naive UTC, or None when absent/unreadable."""

    value = item.get("createdTime")
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


class _Retry(Exception):
    """The Drive outcome is unknown; look again before doing anything else."""


class DriveFolderSource:
    """Read-only view of one owned folder at one expected revision per file."""

    def __init__(self, service: "GoogleDriveDocumentService", token: str, *, max_bytes: int,
                 expected_revision: str | None = None) -> None:
        self._service = service
        self._token = token
        self._max_bytes = max_bytes
        self._expected = expected_revision

    def _entry(self, owner_id: UUID, folder_id: str, item: dict[str, Any]) -> DriveDocumentEntry:
        revision, digest = _revision(item), item.get("sha256Checksum")
        if (
            item.get("ownedByMe") is not True or item.get("trashed") is not False
            or item.get("parents") != [folder_id] or not revision or not isinstance(digest, str)
        ):
            raise DriveError("drive_file_changed", 409)
        if self._expected is not None and revision != self._expected:
            raise DriveError("drive_file_changed", 409)
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            raise DriveError("drive_unavailable", 502) from None
        if size > self._max_bytes:
            raise DriveError("file_too_large", 409)
        return DriveDocumentEntry(
            owner_id=owner_id, folder_id=folder_id, file_id=item["id"], revision=revision,
            pages=(DrivePageSpec(1, str(item.get("name") or "scan")[:255], str(item.get("mimeType") or ""),
                                 size, digest.lower()),),
        )

    async def list_documents(self, *, owner_id: UUID, folder_id: str) -> tuple[DriveDocumentEntry, ...]:
        return tuple([
            self._entry(owner_id, folder_id, item)
            async for item in self._service.children(self._token, folder_id)
            if item.get("mimeType") in SUPPORTED_DRIVE_MIMES
        ])

    async def inspect_document(self, *, owner_id: UUID, folder_id: str, file_id: str) -> DriveDocumentEntry:
        item = await self._service._get(self._token, "/files/" + file_id, {"fields": _FILE_FIELDS})
        if item.get("id") != file_id:
            raise DriveError("drive_file_changed", 409)
        return self._entry(owner_id, folder_id, item)

    async def download_page(self, *, owner_id: UUID, folder_id: str, file_id: str, revision: str,
                            page_index: int) -> bytes:
        try:
            async with self._service._client() as client:
                async with client.stream(
                    "GET", DRIVE_URL + "/files/" + file_id, params={"alt": "media"},
                    headers={"Authorization": "Bearer " + self._token},
                ) as response:
                    if response.status_code != 200:
                        raise DriveError("drive_download_failed", 502)
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > self._max_bytes:
                            raise DriveError("file_too_large", 409)
                    return bytes(data)
        except httpx.HTTPError:
            raise DriveError("drive_download_failed", 502) from None


class GoogleDriveDocumentService(GoogleDriveConnector):
    model = Connection
    state_prefix = STATE_PREFIX

    def __init__(self, session_factory, *, storage: Callable[[], ClipIngestStorage], config: Any = None,
                 transport=None):
        super().__init__(session_factory, transport=transport)
        self._storage = storage
        self.config = config
        self._locks: dict[UUID, asyncio.Lock] = {}

    # --- authorization -------------------------------------------------

    def _request_scope(self, row, scope):
        if scope not in {SCOPE_READONLY, SCOPE_TRASH}:
            raise DriveError("invalid_scope")
        row.oauth_scope = scope
        return scope

    def _pending_scope(self, row):
        return row.oauth_scope or ""

    def _granted_scope(self, row):
        return row.scope or ""

    def _connected(self, row, account, scope):
        if row.account_id != account:
            row.folder_id = row.folder_name = None
            row.last_sync_at = row.last_attempt_at = None
            row.intake_started_at = None
        row.scope, row.oauth_scope = scope, None
        row.trash_enabled = False

    async def disconnect(self, owner: UUID) -> dict[str, Any]:
        async with self._lock(owner), await self.session_factory() as session:
            row = await self._connection(session, owner, lock=True)
            if row:
                row.access_token = row.refresh_token = row.expires_at = None
                row.oauth_state_hash = row.oauth_verifier = row.oauth_expires_at = row.oauth_scope = None
                row.enabled = row.trash_enabled = False
                row.sync_status = "idle"
            await session.commit()
        return await self.settings(owner)

    # --- settings ------------------------------------------------------

    def _lock(self, owner: UUID) -> asyncio.Lock:
        return self._locks.setdefault(owner, asyncio.Lock())

    @staticmethod
    async def _archive(session, owner: UUID) -> KnowledgeNode | None:
        return (await session.execute(
            select(KnowledgeNode).join(DocsLibrary, DocsLibrary.id == KnowledgeNode.docs_library_id).where(
                KnowledgeNode.system_key == ARCHIVE_KEY, KnowledgeNode.archived_at.is_(None),
                DocsLibrary.library_type == "personal", DocsLibrary.owner_user_id == owner)
        )).scalars().one_or_none()

    async def settings(self, owner: UUID) -> dict[str, Any]:
        async with await self.session_factory() as session:
            row = await self._connection(session, owner)
            archive = await self._archive(session, owner)
            counts = dict((await session.execute(
                select(Receipt.status, func.count()).where(Receipt.user_id == owner).group_by(Receipt.status)
            )).all())
            trashed = await session.scalar(select(func.count()).select_from(Receipt).where(
                Receipt.user_id == owner, Receipt.trash_status == "trashed"))
            stamp = row.last_sync_at if row else None
            return {
                "configured": self.configured,
                "connected": bool(row and row.refresh_token),
                "email": row.email if row else None,
                "can_trash": bool(row and row.refresh_token and row.scope == SCOPE_TRASH),
                "folder_id": row.folder_id if row else None,
                "folder_name": row.folder_name if row else None,
                "archive_node_id": str(archive.id) if archive else None,
                "archive_title": archive.title if archive else None,
                "recognition": row.recognition if row and row.recognition else "local",
                "enabled": bool(row and row.enabled),
                "trash_enabled": bool(row and row.trash_enabled),
                "last_sync_at": stamp.replace(tzinfo=timezone.utc).isoformat() if stamp else None,
                "sync_status": row.sync_status if row and row.sync_status else "idle",
                "stored": int(counts.get("stored", 0)),
                "failed": int(counts.get("failed", 0)),
                "waiting": int(counts.get("pending", 0) + counts.get("importing", 0)),
                "excluded": int(counts.get("excluded", 0)),
                "trashed": int(trashed or 0),
            }

    async def _token(self, owner: UUID) -> tuple[str, Connection]:
        async with await self.session_factory() as session:
            row = await self._connection(session, owner, lock=True)
            if row is None or not row.refresh_token or not row.account_id:
                raise DriveError("not_connected", 409)
            token = await self._access(row)
            await session.commit()
            return token, row

    async def folders(self, owner: UUID, *, query: str = "") -> list[dict[str, str]]:
        token, _ = await self._token(owner)
        condition = f"trashed = false and 'me' in owners and mimeType = '{FOLDER_MIME}'"
        if query.strip():
            escaped = query.strip()[:100].replace("\\", "\\\\").replace("'", "\\'")
            condition += f" and name contains '{escaped}'"
        found = []
        async for item in self._list(token, condition):
            if item.get("mimeType") == FOLDER_MIME and isinstance(item.get("name"), str):
                found.append({"id": item["id"], "name": item["name"][:255]})
            if len(found) >= MAX_FOLDER_CHOICES:
                break
        return found

    async def children(self, token: str, folder_id: str):
        query = f"trashed = false and 'me' in owners and '{folder_id}' in parents"
        async for item in self._list(token, query, fields=_FILE_FIELDS):
            if item.get("mimeType") != FOLDER_MIME:
                yield item

    async def configure(self, owner: UUID, *, folder_id: str, enabled: bool, recognition: str,
                        trash_enabled: bool) -> dict[str, Any]:
        if not valid_drive_id(folder_id) or recognition not in {"ai", "local"}:
            raise DriveError("invalid_folder_selection")
        async with self._lock(owner):
            token, current = await self._token(owner)
            if trash_enabled and current.scope != SCOPE_TRASH:
                raise DriveError("trash_scope_required", 409)
            folder = existing = None
            if folder_id != current.folder_id:
                folder = await self._get(token, "/files/" + folder_id,
                                         {"fields": "id,name,mimeType,ownedByMe,trashed,parents"})
                # The Drive root has no parent: the whole Drive is never a scan folder.
                if (folder.get("id") != folder_id or folder.get("mimeType") != FOLDER_MIME
                        or folder.get("ownedByMe") is not True or folder.get("trashed") is not False
                        or not folder.get("parents")):
                    raise DriveError("invalid_folder_selection")
            # The baseline is taken at first activation; pausing and resuming later
            # keeps importing what arrived in between.
            first_start = enabled and current.intake_started_at is None
            if folder is not None or first_start:
                existing = [item async for item in self.children(token, folder_id)]
            async with await self.session_factory() as session:
                row = await self._connection(session, owner, lock=True)
                if row is None or row.account_id != current.account_id or not row.refresh_token:
                    raise DriveError("connection_retry", 409)
                if enabled and await self._archive(session, owner) is None:
                    raise DriveError("archive_missing", 409)
                if folder is not None:
                    row.folder_id, row.folder_name = folder_id, str(folder.get("name") or "")[:255]
                    row.last_sync_at = None
                    row.intake_started_at = None
                if existing is not None:
                    known = set((await session.execute(select(Receipt.file_id).where(
                        Receipt.user_id == owner, Receipt.account_id == row.account_id))).scalars())
                    for item in existing:
                        if item["id"] not in known and _revision(item):
                            session.add(self._receipt(owner, row, item, status="excluded", preexisting=True))
                # Fixed at the first activation of a folder and kept while paused,
                # so files moved in from elsewhere stay preexisting.
                if enabled and row.intake_started_at is None:
                    row.intake_started_at = _now()
                row.recognition, row.enabled, row.trash_enabled = recognition, enabled, trash_enabled
                row.last_attempt_at = None
                row.sync_status = "idle"
                await session.commit()
        return await self.settings(owner)

    # --- intake --------------------------------------------------------

    @staticmethod
    def _receipt(owner: UUID, row: Connection, item: dict[str, Any], **values: Any) -> Receipt:
        try:
            size = max(0, min(int(item.get("size") or 0), 2_147_483_647))
        except (TypeError, ValueError):
            size = 0
        digest = item.get("sha256Checksum")
        return Receipt(
            id=uuid4(), user_id=owner, account_id=row.account_id, folder_id=row.folder_id, file_id=item["id"],
            revision=_revision(item), name=str(item.get("name") or "scan")[:255],
            mime_type=str(item.get("mimeType") or "")[:120], size_bytes=size,
            sha256=digest.lower() if isinstance(digest, str) and len(digest) == 64 else None,
            ocr_coverage={}, **values,
        )

    async def _discover(self, owner: UUID, row: Connection, items: list[dict[str, Any]]) -> list[UUID]:
        """Record new revisions and return the receipts due for import."""

        now = _now()
        seen = {(item["id"], _revision(item)): item for item in items if _revision(item)}
        async with await self.session_factory() as session:
            receipts = list((await session.execute(select(Receipt).where(
                Receipt.user_id == owner, Receipt.account_id == row.account_id))).scalars())
            excluded = {receipt.file_id for receipt in receipts if receipt.status == "excluded"}
            preexisting = {receipt.file_id for receipt in receipts if receipt.preexisting}
            by_revision = {(receipt.file_id, receipt.revision): receipt for receipt in receipts}
            received = {receipt.file_id for receipt in receipts}
            started = row.intake_started_at
            for key, item in seen.items():
                receipt = by_revision.get(key)
                if key[0] in excluded:
                    continue
                if receipt is None:
                    supported = item.get("mimeType") in SUPPORTED_DRIVE_MIMES
                    created = _created_time(item)
                    fresh = started is not None and created is not None and created > started
                    if key[0] in preexisting or not fresh:
                        session.add(self._receipt(
                            owner, row, item, status="excluded", preexisting=True,
                            replacement=key[0] in received,
                        ))
                    else:
                        session.add(self._receipt(
                            owner, row, item, status="pending" if supported else "failed",
                            attempts=0 if supported else MAX_ATTEMPTS, replacement=key[0] in received,
                            error_message=None if supported else _MESSAGES["unsupported_type"],
                        ))
                elif receipt.folder_id == row.folder_id and receipt.status == "missing":
                    receipt.status, receipt.error_message = "pending", None
                    receipt.updated_at = now
            for receipt in receipts:
                if receipt.folder_id != row.folder_id:
                    continue
                if receipt.status in {"pending", "importing", "failed"} and (receipt.file_id, receipt.revision) not in seen:
                    receipt.status, receipt.updated_at = "missing", now
                    receipt.error_message = "取り込む前にDrive側で変更・移動・削除されました。"
            await session.commit()
            return list((await session.execute(select(Receipt.id).where(
                Receipt.user_id == owner, Receipt.account_id == row.account_id, Receipt.folder_id == row.folder_id,
                or_(Receipt.status.in_(("pending", "importing")),
                    (Receipt.status == "failed") & (Receipt.attempts < MAX_ATTEMPTS)
                    & or_(Receipt.next_attempt_at.is_(None), Receipt.next_attempt_at <= now)),
            ).order_by(Receipt.created_at, Receipt.id).limit(MAX_IMPORTS + 1))).scalars())

    @asynccontextmanager
    async def _session(self):
        async with await self.session_factory() as session:
            yield session

    async def _import(self, owner: UUID, row: Connection, token: str, receipt_id: UUID) -> bool:
        async with await self.session_factory() as session:
            receipt = await session.get(Receipt, receipt_id, with_for_update=True)
            archive = await self._archive(session, owner)
            if receipt is None or archive is None:
                return False
            # A crash after Docs commits leaves "importing"; the retry then finds
            # the same file ID and revision already stored instead of a second copy.
            receipt.status, receipt.updated_at = "importing", _now()
            receipt.attempts += 1
            file_id, revision, archive_id = receipt.file_id, receipt.revision, archive.id
            await session.commit()
        storage = self._storage()
        result = error = None
        try:
            result = await DriveDocumentIntakeService(
                session_factory=self._session, storage=storage,
                config=self.config if row.recognition == "ai" else None,
            ).ingest_document(
                owner_id=owner, folder_id=row.folder_id, file_id=file_id, target_node_id=archive_id,
                source=DriveFolderSource(self, token, max_bytes=storage.max_upload_bytes, expected_revision=revision),
            )
        except DriveError as exc:
            error = _MESSAGES.get(exc.code, "Driveから取り込めませんでした。")
        except (ClipIngestError, ClipUploadError) as exc:
            error = str(exc)[:200] or "書類を保存できませんでした。"
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the folder
            logger.warning("Drive document intake failed (%s)", type(exc).__name__)
            error = "書類を保存できませんでした。"
        async with await self.session_factory() as session:
            receipt = await session.get(Receipt, receipt_id, with_for_update=True)
            if receipt is None:
                return False
            receipt.updated_at = _now()
            if result is None:
                receipt.status, receipt.error_message = "failed", error
                receipt.next_attempt_at = _now() + timedelta(minutes=5 * 2 ** min(receipt.attempts, 6))
            else:
                receipt.status, receipt.error_message, receipt.next_attempt_at = "stored", None, None
                receipt.topic_node_id = result.topic_node_id
                receipt.document_sha256 = result.document_sha256
                receipt.duplicate = result.replayed
                receipt.sha256 = result.preservation[0].get("original_sha256") or result.preservation[0]["sha256"]
                receipt.preserved_at = _now()
                receipt.ocr_coverage = dict(result.ocr_coverage[0])
                receipt.trash_status = "pending" if row.trash_enabled and not receipt.preexisting else "none"
            await session.commit()
        return result is not None

    async def sync(self, owner: UUID, *, scheduled: bool = False) -> dict[str, Any] | None:
        lock = self._lock(owner)
        if lock.locked() and scheduled:
            return None
        async with lock:
            async with await self.session_factory() as session:
                row = await self._connection(session, owner, lock=True)
                if not row or not row.enabled or not row.refresh_token or not row.folder_id:
                    if scheduled:
                        return None
                    raise DriveError("sync_not_enabled", 409)
                if scheduled and row.last_attempt_at and row.last_attempt_at > _now() - SYNC_INTERVAL:
                    return None
                row.last_attempt_at = _now()
                await session.commit()
            try:
                token, row = await self._token(owner)
                items = [item async for item in self.children(token, row.folder_id)]
                due = await self._discover(owner, row, items)
                complete = len(due) <= MAX_IMPORTS
                for receipt_id in due[:MAX_IMPORTS]:
                    token, _ = await self._token(owner)
                    complete = await self._import(owner, row, token, receipt_id) and complete
                if row.trash_enabled:
                    await self._trash_pending(owner, row)
                status = "ok" if complete else "partial"
            except DriveError as exc:
                await self._finish_sync(owner, exc.code)
                if not scheduled:
                    raise
                return None
            await self._finish_sync(owner, status, more=len(due) > MAX_IMPORTS)
        return await self.settings(owner)

    async def _finish_sync(self, owner: UUID, status: str, *, more: bool = False) -> None:
        async with await self.session_factory() as session:
            row = await self._connection(session, owner, lock=True)
            if row:
                row.sync_status = status
                if status in {"ok", "partial"}:
                    row.last_sync_at = _now()
                if more:
                    row.last_attempt_at = None
                await session.commit()

    # --- recoverable trash ---------------------------------------------

    async def _v2(self, method: str, token: str, file_id: str, *, etag: str | None = None,
                  body: dict[str, Any] | None = None) -> httpx.Response:
        headers = {"Authorization": "Bearer " + token}
        if etag is not None:
            headers["If-Match"] = etag
        try:
            async with self._client() as client:
                return await client.request(
                    method, f"{DRIVE_V2_URL}/files/{file_id}", params={"fields": _V2_FIELDS}, headers=headers,
                    json=body,
                )
        except httpx.HTTPError:
            raise _Retry from None

    async def _verify_stored(self, owner: UUID, receipt: Receipt) -> str | None:
        """Re-open the stored document exactly as Docs does, without Drive."""

        storage = self._storage()
        async with await self.session_factory() as session:
            identity = DriveSourceIdentity(folder_id=receipt.folder_id, file_id=receipt.file_id, revision=receipt.revision)
            topics = set((await session.execute(
                select(DocsClipIngestKey.topic_node_id)
                .join(KnowledgeNode, KnowledgeNode.id == DocsClipIngestKey.topic_node_id)
                .where(DocsClipIngestKey.key_type == DRIVE_REV_KEY_TYPE,
                       DocsClipIngestKey.key_hash == drive_revision_digest(owner, identity),
                       KnowledgeNode.archived_at.is_(None))
            )).scalars())
            if topics != {receipt.topic_node_id}:
                return "stored_copy_ambiguous"
            topic = await session.get(KnowledgeNode, receipt.topic_node_id)
            if topic is None or not await can_read_node(session, topic, owner):
                return "docs_unreadable"
            rows = (await session.execute(
                select(KnowledgeAttachment, KnowledgeNode)
                .join(KnowledgeNode, KnowledgeNode.id == KnowledgeAttachment.node_id)
                .where(KnowledgeNode.parent_id == topic.id, KnowledgeNode.archived_at.is_(None))
            )).all()
            matches = []
            for attachment, node in rows:
                meta = attachment.attachment_metadata or {}
                original = (meta.get("lossless") or {}).get("original_sha256") or meta.get("sha256")
                if original == receipt.sha256:
                    matches.append((attachment, node, meta))
            if len(matches) != 1:
                return "stored_copy_ambiguous"
            attachment, node, meta = matches[0]
            if not await can_read_node(session, node, owner):
                return "docs_unreadable"
        coverage = meta.get("ocr_coverage") or {}
        if (meta.get("recognition_status") != "success" or coverage.get("status") != "complete"
                or coverage.get("unread_pages")):
            return "ocr_incomplete"
        preserved = meta.get("preservation") or {}
        try:
            path = storage.resolve_attachment_path(
                attachment.file_path, mime_type=attachment.mime_type, node_id=attachment.node_id)
            hashes = preserved.get("pdf_page_hashes")
            checked = await asyncio.to_thread(
                verify_stored_page, path, meta, size_bytes=attachment.size_bytes, mime_type=attachment.mime_type,
                original_sha256=receipt.sha256, original_size=receipt.size_bytes, original_mime=receipt.mime_type,
                expected_pdf_page_hashes=tuple(hashes) if hashes else None,
            )
        except (ClipIngestError, ClipUploadError, OSError):
            return "stored_copy_mismatch"
        if receipt.mime_type == "application/pdf":
            if (not checked.get("pdf_verified") or not checked.get("page_order_verified")
                    or checked.get("text_layer_preserved") != preserved.get("text_layer_preserved")
                    or coverage.get("total_pages") != checked.get("file_page_count")):
                return "stored_copy_mismatch"
        elif not checked.get("image_verified"):
            return "stored_copy_mismatch"
        return None

    async def _set_trash(self, receipt_id: UUID, status: str, reason: str | None = None) -> None:
        async with await self.session_factory() as session:
            receipt = await session.get(Receipt, receipt_id, with_for_update=True)
            if receipt:
                receipt.trash_status, receipt.trash_reason, receipt.updated_at = status, reason, _now()
                if status == "trashed":
                    receipt.trashed_at = receipt.trashed_at or _now()
                await session.commit()

    async def _trash_one(self, owner: UUID, row: Connection, receipt: Receipt) -> tuple[str, str | None]:
        if row.scope != SCOPE_TRASH:
            return "blocked", "trash_scope_required"
        if receipt.status != "stored" or not receipt.sha256 or receipt.account_id != row.account_id:
            return "blocked", "not_stored"
        if receipt.folder_id != row.folder_id:
            return "blocked", "receipt_other_folder"
        if receipt.preexisting:
            return "blocked", "preexisting_file"
        reason = await self._verify_stored(owner, receipt)
        if reason:
            return "blocked", reason
        token, _ = await self._token(owner)

        response = await self._v2("GET", token, receipt.file_id)
        if response.status_code == 404:
            return "blocked", "drive_file_missing"
        if response.status_code != 200:
            raise _Retry
        remote = response.json()
        if (remote.get("id") != receipt.file_id or remote.get("ownedByMe") is not True
                or remote.get("headRevisionId") != receipt.revision
                or str(remote.get("sha256Checksum") or "").lower() != receipt.sha256
                or str(remote.get("fileSize")) != str(receipt.size_bytes)):
            return "blocked", "drive_file_changed"
        trashed = (remote.get("labels") or {}).get("trashed")
        if trashed is True:
            # Either our unconfirmed earlier request or the owner's own action.
            return "trashed", None if receipt.trash_status == "trashing" else "already_trashed"
        if trashed is not False:
            return "blocked", "drive_state_unknown"
        if receipt.trash_status == "trashing":
            # The outcome of the interrupted request is unknown; never resend blindly.
            return "blocked", "trash_not_confirmed"
        if [parent.get("id") for parent in remote.get("parents") or []] != [receipt.folder_id]:
            return "blocked", "drive_file_moved"
        etag = remote.get("etag")
        if (remote.get("capabilities") or {}).get("canTrash") is not True:
            return "blocked", "drive_cannot_trash"
        # Require exactly one strong validator, never a wildcard or a list.
        if not isinstance(etag, str) or etag == _PROBE_ETAG or not re.fullmatch(r'"[!#-~]+"', etag):
            return "blocked", "precondition_unsupported"

        # A deliberately wrong ETag must be refused. The body is empty so that a
        # Drive ignoring the precondition cannot change a field, in particular it
        # cannot set trashed=false and restore a document the owner just trashed.
        probe = await self._v2("PATCH", token, receipt.file_id, etag=_PROBE_ETAG, body={})
        if probe.status_code != 412:
            if probe.status_code >= 500 or probe.status_code in {401, 429}:
                raise _Retry
            return "blocked", "precondition_unsupported"

        await self._set_trash(receipt.id, "trashing")
        moved = await self._v2("PATCH", token, receipt.file_id, etag=etag,
                               body={"labels": {"trashed": True}})
        if moved.status_code == 412:
            return "blocked", "drive_file_changed"
        if moved.status_code >= 500 or moved.status_code in {401, 429}:
            raise _Retry
        if moved.status_code != 200:
            return "blocked", "drive_cannot_trash"
        confirmed = await self._v2("GET", token, receipt.file_id)
        if confirmed.status_code != 200:
            raise _Retry
        if (confirmed.json().get("labels") or {}).get("trashed") is not True:
            return "blocked", "trash_not_applied"
        return "trashed", None

    async def _run_trash(self, owner: UUID, row: Connection, receipt: Receipt) -> None:
        try:
            status, reason = await self._trash_one(owner, row, receipt)
        except _Retry:
            return  # "pending"/"trashing" stays and Drive's real state is read next time.
        await self._set_trash(receipt.id, status, reason)

    async def _trash_pending(self, owner: UUID, row: Connection) -> None:
        async with await self.session_factory() as session:
            receipts = list((await session.execute(select(Receipt).where(
                Receipt.user_id == owner, Receipt.account_id == row.account_id, Receipt.status == "stored",
                Receipt.folder_id == row.folder_id, Receipt.trash_status.in_(("pending", "trashing")),
            ).order_by(Receipt.updated_at, Receipt.id).limit(MAX_IMPORTS))).scalars())
        for receipt in receipts:
            await self._run_trash(owner, row, receipt)

    # --- receipts ------------------------------------------------------

    @staticmethod
    def _view(receipt: Receipt) -> dict[str, Any]:
        coverage = receipt.ocr_coverage or {}
        return {
            "id": str(receipt.id), "file_id": receipt.file_id, "revision": receipt.revision, "name": receipt.name,
            "status": receipt.status, "replacement": receipt.replacement, "duplicate": receipt.duplicate,
            "error_message": receipt.error_message,
            "topic_node_id": str(receipt.topic_node_id) if receipt.topic_node_id else None,
            "preserved": receipt.preserved_at is not None,
            "ocr_status": coverage.get("status"), "unread_pages": list(coverage.get("unread_pages") or []),
            "trash_status": receipt.trash_status, "trash_reason": receipt.trash_reason,
            "updated_at": receipt.updated_at.replace(tzinfo=timezone.utc).isoformat(),
        }

    async def receipts(self, owner: UUID, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        async with await self.session_factory() as session:
            rows = list((await session.execute(
                select(Receipt).where(Receipt.user_id == owner)
                .order_by(Receipt.updated_at.desc(), Receipt.id).limit(limit + 1).offset(offset))).scalars())
            return {"items": [self._view(row) for row in rows[:limit]], "has_more": len(rows) > limit}

    async def _owned(self, session, owner: UUID, receipt_id: UUID) -> Receipt:
        receipt = (await session.execute(select(Receipt).where(
            Receipt.id == receipt_id, Receipt.user_id == owner).with_for_update())).scalar_one_or_none()
        if receipt is None:
            raise DriveError("receipt_not_found", 404)
        return receipt

    async def retry(self, owner: UUID, receipt_id: UUID) -> dict[str, Any]:
        """Import one failed, missing or initially excluded file at the owner's request."""

        async with self._lock(owner):
            token, row = await self._token(owner)
            async with await self.session_factory() as session:
                receipt = await self._owned(session, owner, receipt_id)
                if receipt.account_id != row.account_id or receipt.folder_id != row.folder_id:
                    raise DriveError("receipt_other_folder", 409)
                if receipt.status == "stored":
                    return self._view(receipt)
                receipt.status, receipt.error_message = "pending", None
                receipt.attempts, receipt.next_attempt_at = 0, None
                await session.commit()
            await self._import(owner, row, token, receipt_id)
            async with await self.session_factory() as session:
                return self._view(await self._owned(session, owner, receipt_id))

    async def trash(self, owner: UUID, receipt_id: UUID) -> dict[str, Any]:
        """Run the same gate for one stored file; nothing bypasses it."""

        async with self._lock(owner):
            _, row = await self._token(owner)
            async with await self.session_factory() as session:
                receipt = await self._owned(session, owner, receipt_id)
                if receipt.account_id != row.account_id or receipt.folder_id != row.folder_id:
                    raise DriveError("receipt_other_folder", 409)
            if receipt.trash_status != "trashed":
                await self._run_trash(owner, row, receipt)
            async with await self.session_factory() as session:
                return self._view(await self._owned(session, owner, receipt_id))

    async def due_owners(self) -> list[UUID]:
        async with await self.session_factory() as session:
            return list((await session.execute(select(Connection.user_id).where(
                Connection.enabled.is_(True), Connection.refresh_token.is_not(None), Connection.folder_id.is_not(None),
                or_(Connection.last_attempt_at.is_(None), Connection.last_attempt_at <= _now() - SYNC_INTERVAL),
            ).order_by(Connection.last_attempt_at.asc().nullsfirst()).limit(20))).scalars())


class GoogleDriveDocumentWorker:
    """Server lifecycle worker; only owner-enabled connections are polled."""

    def __init__(self, service: GoogleDriveDocumentService):
        self.service = service
        self.task: asyncio.Task | None = None

    async def start(self) -> None:
        if self.service.configured and self.task is None:
            self.task = asyncio.create_task(self._run(), name="drive-document-intake")

    async def stop(self) -> None:
        task, self.task = self.task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            try:
                for owner in await self.service.due_owners():
                    try:
                        await self.service.sync(owner, scheduled=True)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Drive document sync failed (%s)", type(exc).__name__)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Drive document worker unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(60)
