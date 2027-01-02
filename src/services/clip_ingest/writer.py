"""Materialize a validated ClipIngest v5 plan through DocsGraphService (spec 4.2-7).

Runs inside the caller's transaction; the caller commits or rolls back and
owns promoted-file cleanup on failure (``WriteResult.created``).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import and_, event, or_, select

from ...memory.models.knowledge import (
    DocsClipIngestKey,
    DocsLibrary,
    KnowledgeAttachment,
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeSupertag,
)
from ...utils.cancellation import finish_before_cancel, run_in_thread
from ..clip_ingest_policy import is_film_docs_node
from ..clip_ingest_storage import CreatedAttachment
from ..docs_acl import can_write_node
from ..docs_graph_service import DocsGraphService, normalize_docs_title_identity
from .blocks import doc_block_body
from .contract import field_texts, is_redundant_text, normalize_url, slice_field_range, slice_lines, strip_field_label
from .dedupe import find_duplicate, is_legacy_source_heading, target_subtree
from .extract import media_kind, prompt_key
from .models import ClipIngestError, ClipIngestNeedsReviewError, ClipTarget
from .targets import assert_clip_writable, assert_personal_library_boundary

logger = logging.getLogger(__name__)

TOPIC_TITLE_LIMIT = 240
_VERBATIM_DEFAULT_LABEL = {"prompt": "プロンプト", "code": "コード", "quote": "引用"}
_SUPPORTED_FIELD_TYPES = {"text", "long_text", "options", "url", "number", "date", "checkbox"}


@dataclass
class WritePlan:
    target: ClipTarget
    mode: str  # create | append
    title: str
    lead: str
    items: list[dict[str, Any]]
    urls: list[str]
    sources: dict[str, str]
    fields: dict[str, Any] = field(default_factory=dict)
    field_specs: dict[str, dict[str, Any]] = field(default_factory=dict)
    supertag_id: str | None = None
    existing_topic_id: UUID | None = None
    keys: set[tuple[str, str]] = field(default_factory=set)
    required_media: dict[str, int] = field(default_factory=dict)  # SHA-256 → original byte count
    upload_info: dict[str, dict[str, Any]] = field(default_factory=dict)
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)
    generation_metadata: dict[str, Any] = field(default_factory=dict)
    source_refs: list[dict[str, Any]] = field(default_factory=list)
    # ``updated_at`` of the existing topic when the append plan was prepared.
    existing_updated_at: Any = None
    # First write attempt: a concurrent change raises ClipIngestConflict so
    # the caller re-prepares (append mode) once.  Second attempt: append only
    # what the topic does not already have.
    allow_conflict_retry: bool = True
    # Serialize all private archive writes at the owner root, including cross-category deduplication.
    archive_root_id: UUID | None = None
    # Excerpts supplied by an external client are never server-fetched url:N.
    external_source_urls: dict[str, str] = field(default_factory=dict)
    # Entry-point tracking for personal documents (e.g. drive, direct_upload, web_direct, mobile_direct, chat_direct).
    intake_channel: str | None = None
    intake_source_meta: dict[str, str] = field(default_factory=dict)


class ClipIngestConflict(ClipIngestError):
    """The duplicate topic appeared/changed after preparation; re-prepare once."""

    def __init__(self, topic_id: UUID) -> None:
        super().__init__("クリップ取り込み先が並行して更新されました")
        self.topic_id = topic_id


@dataclass
class WriteResult:
    topic: KnowledgeNode
    action: str
    target: KnowledgeNode
    attachments: list[dict[str, Any]] = field(default_factory=list)
    # Files this write published itself; reused attachments are never listed.
    # A caller may pass these to ``cleanup_promoted`` when the transaction fails.
    created: list[CreatedAttachment] = field(default_factory=list)
    duplicate_switched: bool = False
    index_pending: bool = False


def safe_topic_title(title: str, container_title: str) -> str:
    """Keep the topic distinct from its container (deterministic "（Clip）")."""

    text = " ".join(str(title or "").split())[:TOPIC_TITLE_LIMIT] or "クリップ"
    parent = normalize_docs_title_identity(container_title)
    if normalize_docs_title_identity(text) != parent:
        return text
    for suffix in ("（Clip）", "（Clip 2）", "（Clip 3）"):
        candidate = f"{text[: max(1, TOPIC_TITLE_LIMIT - len(suffix))]}{suffix}"
        if normalize_docs_title_identity(candidate) != parent:
            return candidate
    raise ClipIngestError("クリップtopic名の親子境界を確保できません")


def _child_title(title: str, parent_title: str, suffix: str) -> str:
    text = " ".join(str(title or "").split())[:500]
    if text and normalize_docs_title_identity(text) == normalize_docs_title_identity(parent_title):
        return f"{text[: 500 - len(suffix)]}{suffix}"
    return text


def _is_url_row(node: KnowledgeNode) -> bool:
    title = str(node.title or "").strip()
    return title.lower().startswith(("http://", "https://")) or is_legacy_source_heading(title)


def _is_existing_block(content: str, existing_blocks: set[str]) -> bool:
    if not existing_blocks:
        return False
    if content in existing_blocks:
        return True
    stripped = content.strip()
    if not stripped:
        return True
    candidates = [stripped]
    unlabelled = strip_field_label(stripped).strip()
    if unlabelled and unlabelled != stripped:
        candidates.append(unlabelled)
    return any(
        candidate == block.strip() or candidate in block
        for candidate in candidates
        for block in existing_blocks
    )


def _metadata_value_for_field(spec: dict[str, Any], metadata: dict[str, Any]) -> str | None:
    """Verbatim prompt/negative long_text fields filled from generation metadata."""

    name = str(spec.get("name") or "").casefold()
    if "ネガ" in name or "negative" in name:
        return metadata.get("negative") or None
    if "プロンプト" in name or "prompt" in name:
        return metadata.get("prompt") or None
    return None


def _is_positive_prompt_field(spec: dict[str, Any]) -> bool:
    name = str(spec.get("name") or "").casefold()
    return ("プロンプト" in name or "prompt" in name) and "ネガ" not in name and "negative" not in name


def _coerce_field_value(field_type: str, value: Any) -> Any:
    if field_type == "number":
        return float(value)
    if field_type == "date":
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return value
    if field_type == "checkbox":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"true", "1", "yes", "はい", "on"}
    if field_type == "options":
        return value
    return "; ".join(value) if isinstance(value, list) else value


async def _lock(session: Any, node_id: UUID, library_id: UUID) -> KnowledgeNode | None:
    return (
        await session.execute(
            select(KnowledgeNode)
            .where(
                KnowledgeNode.id == node_id,
                KnowledgeNode.docs_library_id == library_id,
                KnowledgeNode.archived_at.is_(None),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().first()


async def _in_subtree(session: Any, library_id: UUID, root_id: UUID, node_id: UUID) -> bool:
    subtree = target_subtree(library_id, [root_id], name="clip_v5_topic_scope")
    found = (await session.execute(select(subtree.c.id).where(subtree.c.id == node_id))).first()
    return found is not None


async def _subtree_attachment_shas(session: Any, library_id: UUID, root_id: UUID) -> set[str]:
    subtree = target_subtree(library_id, [root_id], name="clip_v5_topic_attachments")
    rows = (
        await session.execute(
            select(KnowledgeAttachment.attachment_metadata).where(
                KnowledgeAttachment.node_id.in_(select(subtree.c.id))
            )
        )
    ).scalars().all()
    found: set[str] = set()
    for metadata in rows:
        if not isinstance(metadata, dict):
            continue
        # A losslessly re-encoded scan still counts as the file it came from.
        for value in (metadata.get("sha256"), (metadata.get("lossless") or {}).get("original_sha256")):
            if value:
                found.add(str(value).lower())
    return found


async def _verify_required_media(session, storage, topic, required: dict[str, int]) -> None:
    """Verify both promoted files and attachments reused by duplicate detection."""
    if not required:
        return
    missing = dict(required)
    rows = await session.scalars(
        select(KnowledgeAttachment)
        .join(KnowledgeNode, KnowledgeNode.id == KnowledgeAttachment.node_id)
        .where(KnowledgeNode.parent_id == topic.id, KnowledgeNode.archived_at.is_(None))
    )
    for row in rows:
        digest = (row.attachment_metadata or {}).get("sha256")
        if digest not in missing or row.size_bytes != missing[digest]:
            continue
        path = storage.resolve_attachment_path(row.file_path, mime_type=row.mime_type, node_id=row.node_id)
        if path.stat().st_size == row.size_bytes:
            missing.pop(digest)
    if missing:
        raise ClipIngestNeedsReviewError("投稿の添付を確認できませんでした", review_reason="x_media_failed")


async def _adopt_lossless_image(
    session: Any, original: Path, mime: str, created: list[CreatedAttachment]
) -> tuple[Path, str, int, dict[str, Any]] | None:
    """Store a proven-equivalent smaller WebP; the original goes only after commit.

    The new file is recorded in ``created`` by the thread itself, so a
    cancelled write can still remove it.
    """

    from .lossless_image import LOSSLESS_MIMES, lossless_webp, write_beside

    if mime not in LOSSLESS_MIMES:
        return None

    def convert() -> tuple[Path, str, int, dict[str, Any]] | None:
        try:
            image = lossless_webp(original.read_bytes(), mime)
        except Exception:  # noqa: BLE001 - an unreadable image keeps its original bytes
            return None
        if image is None:
            return None
        digest, size = hashlib.sha256(image.data).hexdigest(), len(image.data)
        stored = write_beside(original, image.data)  # Always a new name.
        info = stored.lstat()
        created.append(CreatedAttachment(stored, info.st_dev, info.st_ino, info.st_mtime_ns, size, digest))
        return stored, digest, size, image.record

    adopted = await finish_before_cancel(run_in_thread(convert))
    if adopted is None:
        return None

    sync_session = session.sync_session
    pending = [original]

    # These hooks run inside commit(): removing a listener there raises, and an
    # exception after the database committed would make callers discard the only
    # remaining copy. They therefore stay registered and act at most once.
    def drop_original(current: Any) -> None:
        try:
            if pending and current.get_nested_transaction() is None:
                pending.pop().unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - a leftover original is harmless
            logger.warning("Lossless scan original could not be removed after commit")

    def rolled_back(_current: Any) -> None:
        pending.clear()

    event.listen(sync_session, "after_commit", drop_original)
    event.listen(sync_session, "after_rollback", rolled_back)
    return adopted


async def write(
    session: Any,
    plan: WritePlan,
    *,
    user_id: UUID,
    uploads: list[Any],
    storage: Any = None,
    graph: DocsGraphService | None = None,
) -> WriteResult:
    graph = graph or DocsGraphService(session)
    target = plan.target
    # edition:personal begin personal
    if plan.archive_root_id is not None:
        root = await _lock(session, plan.archive_root_id, target.docs_library_id)
        from .private_documents import ARCHIVE_KEY, archive_scope
        if root is None or root.system_key != ARCHIVE_KEY:
            raise ClipIngestError("個人書類の保存先が変更されました")
        scope = await archive_scope(session, user_id=user_id, target_node_id=target.node_id)
        if scope is None or scope.root_id != root.id:
            raise ClipIngestError("個人書類の保存先が変更されました")
        tree = target_subtree(target.docs_library_id, [root.id], name="private_document_write_keys")
        from .private_documents import DOC_DIGEST_KEY_TYPE, DRIVE_REV_KEY_TYPE
        from .private_documents import CHANNEL_DRIVE, DriveSourceIdentity, _is_different_drive_revision
        drive_rev_hashes = [value for kind, value in plan.keys if kind == DRIVE_REV_KEY_TYPE]
        doc_hashes = [value for kind, value in plan.keys if kind == DOC_DIGEST_KEY_TYPE]
        page_hashes = [value for kind, value in plan.keys if kind == "sha256"] if plan.mode == "create" else []
        key_conditions = []
        if drive_rev_hashes:
            key_conditions.append(
                and_(DocsClipIngestKey.key_type == DRIVE_REV_KEY_TYPE, DocsClipIngestKey.key_hash.in_(drive_rev_hashes))
            )
            if plan.mode == "create" and doc_hashes:
                key_conditions.append(
                    and_(DocsClipIngestKey.key_type == DOC_DIGEST_KEY_TYPE, DocsClipIngestKey.key_hash.in_(doc_hashes))
                )
        else:
            if doc_hashes:
                key_conditions.append(
                    and_(DocsClipIngestKey.key_type == DOC_DIGEST_KEY_TYPE, DocsClipIngestKey.key_hash.in_(doc_hashes))
                )
            if page_hashes:
                key_conditions.append(
                    and_(DocsClipIngestKey.key_type == "sha256", DocsClipIngestKey.key_hash.in_(page_hashes))
                )
        if key_conditions:
            matched_rows = (await session.execute(select(
                DocsClipIngestKey.topic_node_id, DocsClipIngestKey.key_type
            ).join(
                tree, DocsClipIngestKey.topic_node_id == tree.c.id).where(
                DocsClipIngestKey.docs_library_id == target.docs_library_id,
                or_(*key_conditions),
            ))).all()
            existing_set = {plan.existing_topic_id} if plan.existing_topic_id else set()
            if drive_rev_hashes:
                drive_identity = None
                if plan.intake_source_meta.get("source_file_id") and plan.intake_source_meta.get("source_revision"):
                    drive_identity = DriveSourceIdentity(
                        folder_id=plan.intake_source_meta.get("source_folder_id", ""),
                        file_id=plan.intake_source_meta["source_file_id"],
                        revision=plan.intake_source_meta["source_revision"],
                        source_channel=CHANNEL_DRIVE,
                    )
                conflicting: set[UUID] = set()
                for topic_id, key_type in matched_rows:
                    if topic_id in existing_set:
                        continue
                    if key_type == DOC_DIGEST_KEY_TYPE and drive_identity is not None:
                        if await _is_different_drive_revision(session, topic_id, drive_identity):
                            continue
                    conflicting.add(topic_id)
            else:
                conflicting = {row[0] for row in matched_rows} - existing_set
            if conflicting:
                raise ClipIngestConflict(next(iter(conflicting)))
    # edition:personal end personal
    locked = await _lock(session, target.node_id, target.docs_library_id)
    if locked is None:
        raise ClipIngestError("保存直前の取り込み先検証に失敗しました")
    if target.explicit:
        await assert_personal_library_boundary(session, locked, user_id)
    await assert_clip_writable(session, locked, user_id, source_refs=plan.source_refs)

    mode = plan.mode
    existing_id = plan.existing_topic_id
    switched = False
    if mode == "create" and plan.keys:
        # Re-check under the container lock: another writer may have stored
        # the same clip after preparation.
        match = await find_duplicate(session, targets=[target], keys=plan.keys, urls=plan.urls)
        if match is not None:
            if plan.allow_conflict_retry:
                raise ClipIngestConflict(match.topic_id)
            mode, existing_id, switched = "append", match.topic_id, True

    by_upload = {str(upload.upload_id): upload for upload in uploads}
    topic: KnowledgeNode
    existing_shas: set[str] = set()
    existing_urls: set[str] = set()
    insert_before: float | None = None
    children: list[KnowledgeNode] = []
    if mode == "append":
        if existing_id is None:
            raise ClipIngestError("追記対象を確認できません")
        found = await _lock(session, existing_id, locked.docs_library_id)
        if (
            found is None
            or found.id == locked.id
            or not await _in_subtree(session, locked.docs_library_id, locked.id, found.id)
            or await is_film_docs_node(session, found)
        ):
            raise ClipIngestError("追記対象が登録済み取り込み先の配下ではありません")
        await assert_clip_writable(session, found, user_id, source_refs=plan.source_refs)
        if (
            plan.allow_conflict_retry
            and plan.existing_updated_at is not None
            and found.updated_at != plan.existing_updated_at
        ):
            raise ClipIngestConflict(found.id)
        topic = found
        existing_shas = await _subtree_attachment_shas(session, topic.docs_library_id, topic.id)
        children = list(
            (
                await session.execute(
                    select(KnowledgeNode)
                    .where(
                        KnowledgeNode.parent_id == topic.id,
                        KnowledgeNode.docs_library_id == topic.docs_library_id,
                        KnowledgeNode.archived_at.is_(None),
                    )
                    .order_by(KnowledgeNode.sort_order, KnowledgeNode.created_at)
                )
            ).scalars().all()
        )
        existing_urls = await topic_url_rows(session, children)
        source_rows = [child for child in children if _is_url_row(child)]
        if source_rows:
            insert_before = float(source_rows[0].sort_order)
        existing_texts = {
            normalize_docs_title_identity(child.title) for child in children if not _is_url_row(child)
        }
        existing_blocks = {
            content
            for child in children
            if isinstance(child.body_json, dict)
            and child.body_json.get("format") == "doc_block"
            and (content := str((child.body_json or {}).get("content") or ""))
        }

    # Fields: verbatim long_text from line ranges, else generation metadata.
    field_values: dict[str, Any] = {}
    for field_id, spec in plan.field_specs.items():
        value = plan.fields.get(field_id)
        if isinstance(value, dict):
            value = slice_field_range(plan.sources, value)
        elif value is None and spec.get("verbatim") and plan.generation_metadata:
            value = _metadata_value_for_field(spec, plan.generation_metadata)
        if value in (None, "", []):
            continue
        field_values[field_id] = value
    if mode == "append" and field_values:
        # Only fields defined by the topic's own tags; never orphan values.
        allowed = {str(item.id) for item in (await graph.resolve_node_fields(topic)).values()}
        field_values = {key: value for key, value in field_values.items() if key in allowed}
    if mode == "append" and field_values:
        filled = set(
            str(item)
            for item in (
                await session.execute(
                    select(KnowledgeFieldValue.field_id).where(KnowledgeFieldValue.node_id == topic.id)
                )
            ).scalars().all()
        )
        field_values = {key: value for key, value in field_values.items() if key not in filled}

    # Prompt keys from the stored prompt (text ranges and generation metadata
    # alike) so the same prompt arriving later as text or PNG is a duplicate.
    for field_id, value in field_values.items():
        spec = plan.field_specs.get(field_id) or {}
        if spec.get("verbatim") and _is_positive_prompt_field(spec) and isinstance(value, str):
            key = prompt_key(value)
            if key:
                plan.keys.add(key)
    for item in plan.items:
        if item["type"] == "verbatim" and item.get("kind") == "prompt":
            key = prompt_key(strip_field_label(slice_lines(plan.sources, item)))
            if key:
                plan.keys.add(key)

    # Text rows repeating the lead or a field value (new or already stored) add nothing.
    new_field_texts = field_texts(field_values.values())
    known_texts = [plan.lead, *new_field_texts]
    existing_verbatims: set[str] = set()
    if mode == "append":
        known_texts.append(str(topic.description or ""))
        existing_field_texts = [
            str(text or "")
            for text in (
                await session.execute(
                    select(KnowledgeFieldValue.value_text).where(KnowledgeFieldValue.node_id == topic.id)
                )
            ).scalars().all()
        ]
        known_texts.extend(existing_field_texts)
        existing_verbatims = {
            value for value in (*existing_blocks, *existing_field_texts, *new_field_texts) if value
        }

    # Items: drop images already stored under the topic or repeated in this request.
    items: list[dict[str, Any]] = []
    seen_shas = set(existing_shas)
    if mode != "append":
        existing_texts = set()
    preserve_all_document_pages = plan.archive_root_id is not None and mode == "create"
    for item in plan.items:
        if item["type"] == "image":
            upload = by_upload.get(str(item["upload_id"]))
            if upload is None:
                continue
            sha = str(getattr(upload, "sha256", "") or "").lower()
            if not preserve_all_document_pages:
                if sha and sha in seen_shas:
                    continue
                seen_shas.add(sha)
        elif item["type"] == "text":
            text = str(item.get("text") or "")
            if (
                not text.strip()
                or normalize_docs_title_identity(text) in existing_texts
                or is_redundant_text(text, known_texts)
            ):
                continue
        elif item["type"] == "verbatim" and _is_existing_block(
            slice_lines(plan.sources, item), existing_verbatims
        ):
            continue
        items.append(item)
    urls = [url for url in dict.fromkeys(plan.urls) if url not in existing_urls]
    # The lead is also the first text row (shown in the outline).  An append
    # adds it only when the topic had no lead yet.
    lead_row = str(plan.lead or "").strip() and (mode == "create" or not str(topic.description or "").strip())
    if lead_row and mode == "create":
        items.insert(0, {"type": "text", "text": plan.lead})

    if mode == "append" and not items and not field_values and not urls and not lead_row:
        await _register_keys(session, topic, plan.keys)
        # edition:personal begin personal
        if plan.archive_root_id is not None and plan.intake_channel:
            await _record_intake_channel_on_duplicate(
                session,
                topic,
                channel=plan.intake_channel,
                source_meta=plan.intake_source_meta,
            )
        # edition:personal end personal
        await _verify_required_media(session, storage, topic, plan.required_media)
        return WriteResult(topic=topic, action="duplicate_skip", target=locked, duplicate_switched=switched)

    if mode == "create":
        topic = await graph.create_node(
            docs_library_id=locked.docs_library_id,
            user_id=user_id,
            parent=locked,
            project_id=locked.project_id,
            title=safe_topic_title(plan.title, locked.title),
            sort_order=await graph.first_sort_order(locked.id, locked.docs_library_id),
            source_refs=plan.source_refs,
        )
        topic.description = str(plan.lead or "")[:1000]
        if plan.supertag_id:
            tag = await session.get(KnowledgeSupertag, UUID(str(plan.supertag_id)))
            if tag is not None and tag.docs_library_id == topic.docs_library_id:
                await graph.add_tag(node=topic, tag=tag, user_id=user_id)
    elif not str(topic.description or "").strip() and plan.lead:
        topic.description = str(plan.lead)[:1000]

    for field_id, value in field_values.items():
        schema = await session.get(KnowledgeField, UUID(field_id))
        if schema is None or schema.docs_library_id != topic.docs_library_id:
            continue
        field_type = str(schema.field_type or "text")
        if field_type not in _SUPPORTED_FIELD_TYPES:
            continue
        try:
            coerced = _coerce_field_value(field_type, value)
        except (TypeError, ValueError):
            logger.info("ClipIngest field skipped: invalid %s value", field_type)
            continue
        await graph._set_field_value(node=topic, field=schema, raw_value=coerced, user_id=user_id)

    # Ordering: new rows go before the existing URL rows (append) or in order (create).
    step = None
    if insert_before is not None:
        previous = max(
            (float(child.sort_order) for child in children if float(child.sort_order) < insert_before),
            default=insert_before - 1.0,
        )
        step = (insert_before - previous) / (len(items) + 1)

    if any(item["type"] == "image" for item in items):
        if storage is None:
            raise ClipIngestError("アップロードstagingを利用できません")
        try:
            if not await can_write_node(session, topic, user_id):
                raise ClipIngestError("Docs nodeへの添付書き込み権限がありません")
        except ClipIngestError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ClipIngestError("Docs nodeへの添付書き込み権限を確認できません") from exc

    result = WriteResult(topic=topic, action="create" if mode == "create" else "append", target=locked, duplicate_switched=switched)
    cover: tuple[int, KnowledgeAttachment] | None = None
    rows: list[tuple[KnowledgeAttachment, dict[str, Any]]] = []

    def promote(upload: Any, node_id: UUID) -> str:
        # Runs in a worker thread: plain values only, never the session or ORM
        # rows.  ``created`` is filled there, so a cancelled write still knows
        # what it made (and that a reused attachment is not its own).
        return storage.to_workspace_relative(storage.promote(user_id, upload, node_id, result.created))

    def undo_created() -> None:
        for item in reversed(result.created):
            try:
                if not storage.undo_promote(item):
                    logger.warning("ClipIngest cancelled write kept a file: ownership or original not verified")
            except Exception:  # noqa: BLE001
                logger.exception("ClipIngest cancelled-write cleanup failed")

    try:
        if lead_row and mode == "append" and not is_redundant_text(plan.lead, [topic.title]):
            first_order = min((float(child.sort_order) for child in children), default=None)
            await graph.create_node(
                docs_library_id=topic.docs_library_id,
                user_id=user_id,
                parent=topic,
                project_id=topic.project_id,
                title=" ".join(str(plan.lead).split())[:500],
                sort_order=first_order - 1.0 if first_order is not None else None,
                source_refs=plan.source_refs,
            )
        for index, item in enumerate(items):
            order = insert_before - step * (len(items) - index) if step is not None else None
            body = None
            kind = item["type"]
            if kind == "image":
                upload = by_upload[str(item["upload_id"])]
                title = _child_title(item.get("caption") or upload.file_name, topic.title, "（画像）")
            elif kind == "verbatim":
                content = slice_lines(plan.sources, item)
                external_url = plan.external_source_urls.get(item["source_id"])
                label = item.get("label") or _VERBATIM_DEFAULT_LABEL.get(item["kind"], "原文")
                title = _child_title(label, topic.title, "（原文）")
                body = doc_block_body(
                    content,
                    kind=item["kind"],
                    label=title,
                    source_id=item["source_id"],
                    source_type=(
                        "external"
                        if external_url
                        else (
                            "input"
                            if str(item["source_id"]).startswith("source:")
                            else ("attachment" if str(item["source_id"]).startswith("file:") else "url")
                        )
                    ),
                    source_url=external_url or "",
                    start_line=item["start_line"],
                    end_line=item["end_line"],
                )
            else:
                title = _child_title(item["text"], topic.title, "")
                if normalize_docs_title_identity(title) == normalize_docs_title_identity(topic.title):
                    continue
            if not title:
                continue
            child = await graph.create_node(
                docs_library_id=topic.docs_library_id,
                user_id=user_id,
                parent=topic,
                project_id=topic.project_id,
                title=title,
                body_json=body,
                sort_order=order,
                source_refs=plan.source_refs,
            )
            if kind != "image":
                continue
            if item.get("supertag_system_key"):
                await _apply_record_tag(
                    session, graph, child, str(item["supertag_system_key"]),
                    dict(item.get("field_values") or {}), user_id,
                )
            upload = by_upload[str(item["upload_id"])]
            info = plan.upload_info.get(str(upload.upload_id), {})
            evidence = plan.evidence.get(str(upload.upload_id), {})
            # The media root can be a slow separate drive; never stat/copy it on the loop.
            rel_path = await finish_before_cancel(run_in_thread(promote, upload, child.id))
            mime = str(upload.mime_type or "")
            metadata: dict[str, Any] = {
                "source": info.get("source") or "clip_ingest",
                "sha256": upload.sha256,
                "upload_id": str(upload.upload_id),
                "recognition_status": str(evidence.get("recognition_status") or "not_image"),
                "recognition_provider": str(evidence.get("recognition_provider") or ""),
                "recognition_model": str(evidence.get("recognition_model") or ""),
            }
            if item.get("caption"):
                metadata["caption"] = str(item["caption"])[:240]
            if info.get("document_sha256"):
                metadata["document_sha256"] = str(info["document_sha256"])
            if info.get("page_index") is not None:
                metadata["page_index"] = int(info["page_index"])
            if info.get("page_count") is not None:
                metadata["page_count"] = int(info["page_count"])
            for source_key in ("source_channel", "source_folder_id", "source_file_id", "source_revision"):
                if info.get(source_key):
                    metadata[source_key] = str(info[source_key])
            if metadata.get("source_channel"):
                metadata["received_channels"] = [metadata["source_channel"]]
            if isinstance(evidence.get("ocr_coverage"), dict):
                metadata["ocr_coverage"] = dict(evidence["ocr_coverage"])
            file_name, size_bytes = upload.file_name, upload.size_bytes
            # edition:personal begin personal
            if metadata["source"] == "personal_document_archive":
                from .private_documents import verify_preserved_original

                verified_path = storage.resolve_attachment_path(rel_path, mime_type=mime, node_id=child.id)
                preservation = await finish_before_cancel(run_in_thread(partial(
                    verify_preserved_original,
                    verified_path,
                    expected_sha256=upload.sha256,
                    expected_size=upload.size_bytes,
                    mime_type=mime,
                )))
                if info.get("page_index") is not None:
                    preservation["page_index"] = int(info["page_index"])
                if info.get("page_count") is not None:
                    preservation["page_count"] = int(info["page_count"])
                metadata["preservation"] = preservation
                lossless = await _adopt_lossless_image(session, verified_path, mime, result.created)
                if lossless is not None:
                    destination, stored_sha, stored_size, record = lossless
                    rel_path = storage.to_workspace_relative(destination)
                    mime = "image/webp"
                    metadata["sha256"] = stored_sha
                    metadata["lossless"] = {**record, "original_file_name": upload.file_name}
                    file_name = f"{Path(upload.file_name).stem}.webp"
                    size_bytes = stored_size
            # edition:personal end personal
            if evidence.get("recognition_status") == "success" and evidence.get("recognition"):
                metadata["alt_text"] = str(evidence["recognition"])[:500]
            row = KnowledgeAttachment(
                node_id=child.id,
                file_name=file_name,
                file_path=rel_path,
                mime_type=mime,
                size_bytes=size_bytes,
                sort_order=0.0,
                media_kind=media_kind(mime),
                width=info.get("width"),
                height=info.get("height"),
                duration_ms=info.get("duration_ms"),
                attachment_metadata=metadata,
                created_by=user_id,
            )
            session.add(row)
            rows.append((row, {"upload_id": str(upload.upload_id), "node_id": str(child.id)}))
            if mime.startswith("image/"):
                rank = 1 if metadata["source"] == "clip_preview" else 0
                if cover is None or rank < cover[0]:
                    cover = (rank, row)
        for url in urls:
            await graph.create_node(
                docs_library_id=topic.docs_library_id,
                user_id=user_id,
                parent=topic,
                project_id=topic.project_id,
                title=url,
                source_refs=plan.source_refs,
            )
        await session.flush()
        await _verify_required_media(session, storage, topic, plan.required_media)
        for row, payload in rows:
            result.attachments.append(
                {
                    **payload,
                    "attachment_id": str(row.id),
                    "file_name": row.file_name,
                    "mime_type": row.mime_type,
                    "size_bytes": row.size_bytes,
                    "sha256": (row.attachment_metadata or {}).get("sha256"),
                    "media_kind": row.media_kind,
                }
            )
            # edition:personal begin personal
            if (row.attachment_metadata or {}).get("source") == "personal_document_archive":
                continue
            # edition:personal end personal
            try:
                from ..media_index_worker import queue_media_after_commit

                queue_media_after_commit(session, user_id, "docs_attachment", row.id)
            except Exception:  # noqa: BLE001 - indexing is best effort
                logger.warning("ClipIngest media index queue failed", exc_info=True)
                result.index_pending = True
        if cover is not None and not (topic.display_props or {}).get("cover_attachment_id"):
            topic.display_props = {**(topic.display_props or {}), "cover_attachment_id": str(cover[1].id)}
        await _register_keys(session, topic, plan.keys)
        if plan.archive_root_id is not None and mode == "create":
            # edition:personal begin personal
            from ..personal_document_followups import record_followups

            await record_followups(
                session,
                owner_id=user_id,
                topic_id=topic.id,
                evidence=[
                    plan.evidence.get(str(item["upload_id"])) for item in items if item["type"] == "image"
                ],
            )
            # edition:personal end personal
            pass
        topic.updated_by = user_id
        topic.updated_at = datetime.utcnow()
        await graph.record_node_change(
            topic,
            user_id,
            "クリップ取り込み" if mode == "create" else "クリップ取り込みから追記",
            plan.source_refs,
        )
        await session.flush()
        if storage is not None and uploads and not bool(getattr(storage, "defer_staging_cleanup", False)):
            await storage.cleanup_uploads(user_id, [upload.upload_id for upload in uploads])
    except asyncio.CancelledError:
        # Every thread above has ended by now; the caller rolls back after this.
        if result.created:
            await finish_before_cancel(run_in_thread(undo_created))
        raise
    except Exception as exc:
        if storage is not None and not bool(getattr(storage, "defer_staging_cleanup", False)):
            try:
                storage.cleanup_promoted(result.created)
                await storage.cleanup_uploads(user_id, [upload.upload_id for upload in uploads])
            except Exception:  # noqa: BLE001
                logger.exception("ClipIngest promoted-file cleanup failed")
            result.created.clear()
        if isinstance(exc, ClipIngestError):
            raise
        if isinstance(exc, (PermissionError, ValueError)):
            raise ClipIngestError(str(exc) or "Docsへの保存に失敗しました") from exc
        raise ClipIngestError("添付ファイルまたはDocsの保存に失敗しました") from exc
    result.index_pending = result.index_pending or bool(getattr(graph, "index_pending", False))
    return result


async def topic_url_rows(session: Any, children: list[KnowledgeNode]) -> set[str]:
    """Normalized URL rows of a topic, including legacy rows under 出典."""

    urls: set[str] = set()
    titles = [str(child.title or "").strip() for child in children]
    legacy_heading_ids = [child.id for child in children if is_legacy_source_heading(child.title)]
    if legacy_heading_ids:
        titles.extend(
            str(row or "").strip()
            for row in (
                await session.execute(
                    select(KnowledgeNode.title).where(
                        KnowledgeNode.parent_id.in_(legacy_heading_ids),
                        KnowledgeNode.archived_at.is_(None),
                    )
                )
            ).scalars().all()
        )
    for title in titles:
        if title.lower().startswith(("http://", "https://")):
            try:
                urls.add(normalize_url(title))
            except ValueError:
                urls.add(title)
    return urls


async def _library_tag(session: Any, library_id: UUID, system_key: str) -> KnowledgeSupertag | None:
    return (
        await session.execute(
            select(KnowledgeSupertag).where(
                KnowledgeSupertag.docs_library_id == library_id,
                KnowledgeSupertag.system_key == system_key,
            )
        )
    ).scalars().first()


async def _apply_record_tag(
    session: Any,
    graph: DocsGraphService,
    node: KnowledgeNode,
    system_key: str,
    values: dict[str, Any],
    user_id: UUID,
) -> None:
    """Tag a child record with a system supertag and set fields by system_key."""

    tag = await _library_tag(session, node.docs_library_id, system_key)
    if tag is None:
        library = await session.get(DocsLibrary, node.docs_library_id)
        if library is not None:
            from ..docs_workspace import seed_default_docs_supertags

            await seed_default_docs_supertags(session, library)
            tag = await _library_tag(session, node.docs_library_id, system_key)
    if tag is None:
        logger.warning("ClipIngest record supertag unavailable: %s", system_key)
        return
    await graph.add_tag(node=node, tag=tag, user_id=user_id)
    schemas = {
        str(item.system_key): item
        for item in (
            await session.execute(select(KnowledgeField).where(KnowledgeField.supertag_id == tag.id))
        ).scalars().all()
        if item.system_key
    }
    for key, value in values.items():
        schema = schemas.get(key)
        if schema is None or value in (None, "", []):
            continue
        field_type = str(schema.field_type or "text")
        if field_type not in _SUPPORTED_FIELD_TYPES:
            continue
        try:
            coerced = _coerce_field_value(field_type, value)
        except (TypeError, ValueError):
            logger.info("ClipIngest record field skipped: invalid %s value", field_type)
            continue
        await graph._set_field_value(node=node, field=schema, raw_value=coerced, user_id=user_id)


# edition:personal begin personal
async def _record_intake_channel_on_duplicate(
    session: Any,
    topic: KnowledgeNode,
    *,
    channel: str,
    source_meta: dict[str, str] | None = None,
) -> None:
    """Record cross-entry receipt metadata on existing archive attachments without modifying files."""

    attachments = (
        await session.execute(
            select(KnowledgeAttachment)
            .join(KnowledgeNode, KnowledgeNode.id == KnowledgeAttachment.node_id)
            .where(
                KnowledgeNode.parent_id == topic.id,
                KnowledgeNode.docs_library_id == topic.docs_library_id,
                KnowledgeNode.archived_at.is_(None),
            )
        )
    ).scalars().all()
    changed = False
    for row in attachments:
        meta = dict(row.attachment_metadata or {})
        if meta.get("source") != "personal_document_archive":
            continue
        received: list[str] = []
        existing_origin = meta.get("source_channel")
        if isinstance(existing_origin, str) and existing_origin:
            received.append(existing_origin)
        for item in meta.get("received_channels") or []:
            if isinstance(item, str) and item and item not in received:
                received.append(item)
        if channel not in received:
            received.append(channel)
        updated = False
        if meta.get("received_channels") != received:
            meta["received_channels"] = received
            updated = True
        if source_meta:
            receipt = {"channel": channel, **{k: str(v) for k, v in source_meta.items() if v}}
            receipts = [dict(r) for r in (meta.get("intake_receipts") or []) if isinstance(r, dict)]
            if receipt not in receipts:
                receipts.append(receipt)
                meta["intake_receipts"] = receipts
                updated = True
        if updated:
            row.attachment_metadata = meta
            changed = True
    if changed:
        await session.flush()
# edition:personal end personal


async def _register_keys(session: Any, topic: KnowledgeNode, keys: set[tuple[str, str]]) -> None:
    if not keys:
        return
    existing = set(
        (
            await session.execute(
                select(DocsClipIngestKey.key_type, DocsClipIngestKey.key_hash).where(
                    DocsClipIngestKey.docs_library_id == topic.docs_library_id,
                    DocsClipIngestKey.topic_node_id == topic.id,
                )
            )
        ).all()
    )
    for key_type, value in sorted(keys):
        if (key_type, value) in existing:
            continue
        session.add(
            DocsClipIngestKey(
                docs_library_id=topic.docs_library_id,
                topic_node_id=topic.id,
                key_type=key_type,
                key_hash=value,
            )
        )
    await session.flush()
