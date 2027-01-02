"""Docs側の個人台帳ノード・スーパータグ・既存の取り込み経路の呼び出し。"""

from __future__ import annotations

import io
import logging
from datetime import datetime
from typing import Any, Callable
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from starlette.datastructures import Headers, UploadFile

from ...memory.models.knowledge import KnowledgeField, KnowledgeNode, KnowledgeSupertag

logger = logging.getLogger(__name__)

PERSONAL_LEDGER_KEY = "personal_ledger"
PERSONAL_LEDGER_TITLE = "個人台帳"
LEDGER_SECTIONS: dict[str, tuple[str, str]] = {
    "people": ("personal_ledger_people", "人物"),
    "contracts": ("personal_ledger_contracts", "契約・サブスク"),
    "purchases": ("personal_ledger_purchases", "購入品・家電"),
}


async def ensure_personal_ledger_root(session: Any, owner_user_id: UUID) -> KnowledgeNode:
    """ルートの「個人台帳」ノードを冪等に取得・作成する。"""

    from ..docs_graph_service import DocsGraphService

    service = DocsGraphService(session)
    library = await service.ensure_library(owner_user_id)

    async def find_by_key() -> KnowledgeNode | None:
        return await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                KnowledgeNode.system_key == PERSONAL_LEDGER_KEY,
                KnowledgeNode.archived_at.is_(None),
            )
        )

    async def find_by_title() -> KnowledgeNode | None:
        return await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                KnowledgeNode.parent_id.is_(None),
                KnowledgeNode.title == PERSONAL_LEDGER_TITLE,
                KnowledgeNode.archived_at.is_(None),
            )
        )

    node = await find_by_key() or await find_by_title()
    if node is not None:
        if not node.system_key:
            node.system_key = PERSONAL_LEDGER_KEY
            await session.flush()
        return node
    try:
        async with session.begin_nested():
            node = await service.create_node(
                docs_library_id=library.id,
                user_id=owner_user_id,
                title=PERSONAL_LEDGER_TITLE,
                system_key=PERSONAL_LEDGER_KEY,
            )
    except IntegrityError:
        node = await find_by_key() or await find_by_title()
        if node is None:
            raise
    return node


async def ensure_personal_ledger_section(
    session: Any, owner_user_id: UUID, section: str
) -> KnowledgeNode:
    """個人台帳配下のセクション（人物 / 契約・サブスク / 購入品・家電）を冪等に取得・作成する。"""

    from ..docs_graph_service import DocsGraphService

    if section not in LEDGER_SECTIONS:
        raise ValueError(f"未対応の個人台帳セクションです: {section}")
    section_key, section_title = LEDGER_SECTIONS[section]
    service = DocsGraphService(session)
    library = await service.ensure_library(owner_user_id)

    async def find_by_key() -> KnowledgeNode | None:
        return await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                KnowledgeNode.system_key == section_key,
                KnowledgeNode.archived_at.is_(None),
            )
        )

    node = await find_by_key()
    if node is not None:
        return node

    root = await ensure_personal_ledger_root(session, owner_user_id)

    async def find_under_root() -> KnowledgeNode | None:
        return await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                KnowledgeNode.parent_id == root.id,
                KnowledgeNode.title == section_title,
                KnowledgeNode.archived_at.is_(None),
            )
        )

    node = await find_under_root()
    if node is not None:
        if not node.system_key:
            node.system_key = section_key
            await session.flush()
        return node

    try:
        async with session.begin_nested():
            node = await service.create_node(
                docs_library_id=library.id,
                user_id=owner_user_id,
                title=section_title,
                parent=root,
                system_key=section_key,
            )
    except IntegrityError:
        node = await find_by_key() or await find_under_root()
        if node is None:
            raise
    return node


async def ensure_supertag_with_fields(
    session: Any,
    docs_library_id: UUID,
    *,
    name: str,
    system_key: str,
    fallback_system_keys: tuple[str, ...] = (),
    fields: list[tuple[str, str, str | None]],
) -> KnowledgeSupertag:
    """指定スーパータグと必要フィールドを冪等に確保する。"""

    tag = await session.scalar(
        select(KnowledgeSupertag).where(
            KnowledgeSupertag.docs_library_id == docs_library_id,
            KnowledgeSupertag.name == name,
        )
    )
    if tag is None:
        keys = (system_key, *fallback_system_keys)
        tag = await session.scalar(
            select(KnowledgeSupertag).where(
                KnowledgeSupertag.docs_library_id == docs_library_id,
                KnowledgeSupertag.system_key.in_(keys),
            )
        )
    if tag is None:
        tag = KnowledgeSupertag(
            docs_library_id=docs_library_id,
            name=name,
            system_key=system_key,
            base_type="record",
        )
        session.add(tag)
        await session.flush()

    existing_fields = list(
        (
            await session.scalars(
                select(KnowledgeField).where(KnowledgeField.supertag_id == tag.id)
            )
        ).all()
    )
    existing_names = {f.name for f in existing_fields}
    existing_keys = {f.system_key for f in existing_fields if f.system_key}
    next_order = max((f.sort_order or 0 for f in existing_fields), default=-1) + 1
    for field_name, field_type, field_key in fields:
        if field_name in existing_names or (field_key and field_key in existing_keys):
            continue
        session.add(
            KnowledgeField(
                docs_library_id=docs_library_id,
                supertag_id=tag.id,
                name=field_name,
                system_key=field_key,
                field_type=field_type,
                required=False,
                sort_order=next_order,
            )
        )
        next_order += 1
        existing_names.add(field_name)
        if field_key:
            existing_keys.add(field_key)
    await session.flush()
    return tag


async def ensure_person_supertag(session: Any, docs_library_id: UUID) -> KnowledgeSupertag:
    return await ensure_supertag_with_fields(
        session,
        docs_library_id,
        name="人物",
        system_key="personal_person",
        fallback_system_keys=("person", "contact"),
        fields=[
            ("関係", "text", "person_relation"),
            ("接点", "text", "person_channels"),
            ("会社・所属", "text", "person_affiliation"),
            ("連絡先", "text", "person_contact"),
        ],
    )


async def ensure_contract_supertag(session: Any, docs_library_id: UUID) -> KnowledgeSupertag:
    return await ensure_supertag_with_fields(
        session,
        docs_library_id,
        name="契約・サブスク",
        system_key="personal_contract",
        fields=[
            ("契約先", "text", "contract_provider"),
            ("料金", "text", "contract_price"),
            ("更新日", "text", "contract_renewal_date"),
            ("解約条件", "text", "contract_cancellation_terms"),
        ],
    )


async def ensure_purchase_supertag(session: Any, docs_library_id: UUID) -> KnowledgeSupertag:
    return await ensure_supertag_with_fields(
        session,
        docs_library_id,
        name="購入品・家電",
        system_key="personal_purchase",
        fields=[
            ("購入日", "text", "purchase_date"),
            ("価格", "text", "purchase_price"),
            ("保証期限", "text", "purchase_warranty_until"),
        ],
    )


async def create_or_update_ledger_entry(
    session: Any,
    owner_user_id: UUID,
    *,
    section: str,
    title: str,
    description: str,
    supertag_fn: Callable[[Any, UUID], Any],
    field_values: dict[str, Any],
    memo_lines: list[str] | None = None,
) -> str:
    """個人台帳セクション配下にフラットな台帳ノードを作成または更新し、スーパータグとフィールドを設定する。"""

    from ..docs_graph_service import DocsGraphService

    service = DocsGraphService(session)
    parent = await ensure_personal_ledger_section(session, owner_user_id, section)
    clean_title = (title or "").strip()[:200] or f"{LEDGER_SECTIONS[section][1]} {datetime.now().strftime('%Y-%m-%d')}"
    node = await session.scalar(
        select(KnowledgeNode).where(
            KnowledgeNode.docs_library_id == parent.docs_library_id,
            KnowledgeNode.parent_id == parent.id,
            KnowledgeNode.archived_at.is_(None),
            func.lower(KnowledgeNode.title) == clean_title.lower(),
        )
    )
    clean_desc = (description or "").strip()[:1000]
    if node is None:
        node = await service.create_node(
            docs_library_id=parent.docs_library_id,
            user_id=owner_user_id,
            title=clean_title,
            description=clean_desc or None,
            parent=parent,
        )
    elif clean_desc and clean_desc != (node.description or "").strip():
        await service.update_node(
            node=node,
            user_id=owner_user_id,
            description=clean_desc,
        )

    tag = await supertag_fn(session, parent.docs_library_id)
    await service.add_tag(node=node, tag=tag, user_id=owner_user_id)
    filtered = {k: v for k, v in field_values.items() if v not in (None, "", [])}
    if filtered:
        await service.set_fields(node=node, values=filtered, user_id=owner_user_id)

    if memo_lines:
        existing_children = set(
            (
                await session.scalars(
                    select(KnowledgeNode.title).where(
                        KnowledgeNode.parent_id == node.id,
                        KnowledgeNode.archived_at.is_(None),
                    )
                )
            ).all()
        )
        for raw_line in memo_lines[:20]:
            line = raw_line.strip()[:500]
            if not line or line in existing_children:
                continue
            await service.create_node(
                docs_library_id=parent.docs_library_id,
                user_id=owner_user_id,
                title=line,
                parent=node,
            )
            existing_children.add(line)

    await session.flush()
    return str(node.id)


async def stage_original(storage: Any, owner_user_id: UUID, *, data: bytes, filename: str, mime: str) -> str:
    upload = UploadFile(
        file=io.BytesIO(data), filename=filename or "upload",
        headers=Headers({"content-type": mime or "application/octet-stream"}),
    )
    staged = await storage.stage_upload(owner_user_id, upload)
    return str(staged.upload_id)


async def run_docs_ingest(
    session: Any,
    *,
    config: Any,
    storage: Any,
    plan_llm_factory: Any,
    owner_user_id: UUID,
    source: str,
    upload_ids: list[str],
    fetch_source: str | None = None,
    original_source: str | None = None,
    posts: list[dict] | None = None,
    target_node_id: UUID | None = None,
    require_private_document: bool = False,
    quality: str = "auto",
    is_retry: bool = False,
    plan_session_factory: Any = None,
) -> dict[str, Any]:
    """既存の取り込み経路をそのまま実行し、開くノードの情報を返す。

    ``plan_session_factory`` を渡すと、準備中の読取は短い別sessionで行い、
    分類・認識・文章作成を待つ間は書込用の ``session`` を使わない。
    """

    from ...utils.cancellation import finish_before_cancel
    from ..docs_ingest_service import DocsIngestService

    service = DocsIngestService(
        session, config=config, storage=storage, plan_session_factory=plan_session_factory,
    )
    kwargs: dict[str, Any] = {
        "user_id": owner_user_id, "source": source, "upload_ids": upload_ids,
        "fetch_source": fetch_source,
        "original_source": original_source,
        "prepare_post": post_preparer(posts, original_source),
        "target_node_id": target_node_id,
    }
    if require_private_document:
        result = await service.run(plan_llm=None, require_private_document=True, **kwargs)
    else:
        if plan_llm_factory is None:
            raise RuntimeError("取り込み用のモデルが設定されていません")
        async with plan_llm_factory(user_id=str(owner_user_id), session_id=None, project_id=None) as llm:
            result = await service.run(
                plan_llm=llm,
                quality=quality if quality in {"auto", "high"} else "auto",
                is_retry=bool(is_retry),
                clip_ingest_route=getattr(llm, "clip_ingest_route", None),
                clip_ingest_client=getattr(llm, "clip_ingest_client", None),
                **kwargs,
            )
    await finish_before_cancel(session.commit())
    return {
        "open_node_id": str(getattr(result, "open_node_id", "") or ""),
        "open_node_title": str(getattr(result, "open_node_title", "") or ""),
        "action": str(getattr(result, "action", "") or ""),
        "target_label": str(getattr(result, "target_label", "") or ""),
    }


async def personal_archive_node_id(session: Any, owner_user_id: UUID) -> UUID | None:
    """スキャン書類の保存先がある場合だけ、そこへも原本を残す。"""

    from ...memory.models.knowledge import DocsLibrary
    from ..clip_ingest.private_documents import ARCHIVE_KEY

    return await session.scalar(
        select(KnowledgeNode.id)
        .join(DocsLibrary, DocsLibrary.id == KnowledgeNode.docs_library_id)
        .where(
            DocsLibrary.owner_user_id == owner_user_id,
            KnowledgeNode.system_key == ARCHIVE_KEY,
            KnowledgeNode.archived_at.is_(None),
        )
        .limit(1)
    )


def post_preparer(posts: list[dict] | None, original: str | None):
    """公開投稿の原文と添付はモデルの出力から再構成しない。"""
    from functools import partial

    if not posts or not any(post.get("provider") for post in posts):
        return None
    return partial(_prepare_post, posts=posts, original=original or "")


async def _prepare_post(clip, *, posts, original, user_id, storage, read_scope, config):
    from ..clip_ingest.contract import normalize_newlines
    from ..clip_ingest.models import ClipIngestNeedsReviewError
    from ..clip_ingest.targets import load_targets
    from . import x_posts

    plan = clip.write_plan
    async with read_scope() as session:
        if plan.target.explicit:
            targets = await load_targets(session, user_id)
            if not any(target.node_id == plan.target.node_id for target in targets):
                raise ClipIngestNeedsReviewError("投稿は登録済みDocs倉庫を指定してください")
        if plan.mode == "create" and not plan.supertag_id:
            tag = await session.scalar(select(KnowledgeSupertag).where(
                KnowledgeSupertag.docs_library_id == plan.target.docs_library_id,
                KnowledgeSupertag.system_key == "card",
            ))
            if tag:
                plan.supertag_id = str(tag.id)
                clip.supertag_name = tag.name

    # 添付以外のモデル生成行は見出しや要約になり得る。本文は直接原文から作る。
    # ただし添付テキストの原文（file:）と既存の添付行（image）は保持する。
    plan.lead = ""
    existing_images = [item for item in plan.items if item["type"] == "image"]
    file_verbatims = [
        item
        for item in plan.items
        if item["type"] == "verbatim" and str(item.get("source_id") or "").startswith("file:")
    ]
    post_verbatims: list[dict[str, Any]] = []

    def add_original(text: str, label: str) -> None:
        if not text or not text.strip():
            return
        text = normalize_newlines(text)
        key = f"source:{len(plan.sources)}"
        plan.sources[key] = text
        post_verbatims.append({
            "type": "verbatim", "kind": "quote", "label": label, "source_id": key,
            "start_line": 1, "end_line": text.count("\n") + 1,
        })

    if x_posts.remaining_source(original):
        add_original(original, "入力原文")
    for post in posts:
        for part in (post, post.get("quote") or {}):
            add_original(part.get("text"), "投稿原文" if part is post else "引用投稿")
            add_original(part.get("article"), part.get("article_title") or "記事原文")
    plan.items = [*post_verbatims, *file_verbatims, *existing_images]
    post_urls = [post["url"] for post in posts]
    plan.urls = list(dict.fromkeys([url for url in plan.urls if url not in post_urls] + post_urls))
    if not x_posts.has_media(posts):
        return
    media_limit = min(x_posts.MEDIA_MAX_BYTES, storage.max_upload_bytes)
    files = await x_posts.download_media(posts, config=config, user_id=user_id, max_bytes=media_limit)
    staged = []
    try:
        if not files:
            raise ValueError("no media")
        for filename, mime, data in files:
            upload = await storage.stage_upload(user_id, UploadFile(
                file=io.BytesIO(data), filename=filename, headers=Headers({"content-type": mime}),
            ))
            staged.append(upload.upload_id)
            key = str(upload.upload_id)
            clip.uploads.append(upload)
            plan.required_media[upload.sha256] = len(data)
            plan.upload_info[key] = {"source": "x_post"}
            plan.items.append({"type": "image", "upload_id": key, "caption": filename})
    except BaseException as exc:
        if staged:
            await storage.cleanup_uploads(user_id, staged)
        if not isinstance(exc, Exception):
            raise
        raise ClipIngestNeedsReviewError(
            "X投稿の添付を準備できませんでした", review_reason="x_media_failed",
        ) from exc
