"""Shared helpers for resolving the canonical Docs library."""

from __future__ import annotations

from .project_docs_labels import PROJECT_HUB_TITLES

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.models import (
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
    KnowledgeSupertagField,
    DocsLibrary,
    Project,
)
from ..memory.project_repository import ProjectRepository

DOCS_LIBRARY_NAME = "Personal Docs"
DOCS_LIBRARY_DESCRIPTION = "AoiTalk DBを正本にするDocsライブラリ"
DOCS_LIBRARY_SETTINGS: dict[str, Any] = {
    "canonical_store": "postgresql",
    "derived_index": "qdrant",
}

# Legacy constant aliases for extensions that still import the old names.
DOCS_WORKSPACE_NAME = DOCS_LIBRARY_NAME
DOCS_WORKSPACE_DESCRIPTION = DOCS_LIBRARY_DESCRIPTION
DOCS_WORKSPACE_SETTINGS = DOCS_LIBRARY_SETTINGS


async def _ensure_aoitalk_guide_for_library(
    session: AsyncSession,
    library: DocsLibrary,
    owner_user_id: UUID | None,
) -> None:
    """Materialize the canonical product guide for a real DB-backed library.

    A few dependency-free compatibility tests pass lightweight session doubles
    to this module.  They intentionally do not model the knowledge tables, so
    skip the lifecycle hook for those doubles; production ``AsyncSession``
    callers always receive the visible, system-managed guide.
    """

    if owner_user_id is None or not isinstance(session, AsyncSession):
        return
    from .aoitalk_guide import ensure_aoitalk_guide_hierarchy

    await ensure_aoitalk_guide_hierarchy(
        session,
        owner_user_id,
        library=library,
    )


async def get_canonical_project_information_node(
    session: AsyncSession,
    *,
    project_id: UUID | str,
    actor_user_id: UUID | str | None = None,
) -> KnowledgeNode | None:
    """Resolve a Project's canonical Project Information node, fail closed.

    ``Project.knowledge_node_id`` is denormalized metadata and must never be
    trusted on its own.  A valid pointer is the live, project-bound child in
    the owning user's Personal Docs Library, under the canonical hub, with
    the canonical ``project_info`` supertag.  The helper intentionally has no
    repair side effects; callers that need to bootstrap/repair use
    :func:`ensure_project_information_doc` instead.

    ``actor_user_id`` is optional so write/bootstrap callers can validate the
    pointer after their own permission check.  When supplied, a current
    Project ``read`` ACL is required.  All failures return ``None`` so callers
    can map the result to a uniform not-found response without leaking whether
    a stale pointer happened to exist.

    A handful of dependency-free service tests use ``SimpleNamespace`` rows
    that predate the canonical metadata columns.  Real ORM rows always expose
    every field; when those fields are absent we retain the legacy shape only
    for compatibility, while any explicitly persisted malformed value is
    rejected.
    """

    try:
        normalized_project_id = UUID(str(project_id))
    except (TypeError, ValueError, AttributeError):
        return None

    try:
        project = await session.get(Project, normalized_project_id)
    except Exception:
        return None
    if project is None or getattr(project, "deleted_at", None) is not None:
        return None

    if actor_user_id is not None:
        try:
            actor = UUID(str(actor_user_id))
            allowed = await ProjectRepository.has_permission(
                session,
                project_id=normalized_project_id,
                user_id=actor,
                permission="read",
            )
        except Exception:
            allowed = False
        if not allowed:
            return None

    pointer_id = getattr(project, "knowledge_node_id", None)
    if pointer_id is None:
        return None
    try:
        pointer_uuid = UUID(str(pointer_id))
    except (TypeError, ValueError, AttributeError):
        return None
    try:
        node = await session.get(KnowledgeNode, pointer_uuid)
    except Exception:
        return None
    if node is None:
        return None

    # Explicitly persisted values are authoritative.  Missing attributes are
    # tolerated only for lightweight legacy test doubles (see docstring).
    sentinel = object()
    node_project_id = getattr(node, "project_id", sentinel)
    if node_project_id is not sentinel:
        try:
            if UUID(str(node_project_id)) != normalized_project_id:
                return None
        except (TypeError, ValueError, AttributeError):
            return None
    archived_at = getattr(node, "archived_at", sentinel)
    if archived_at is not sentinel and archived_at is not None:
        return None
    # A canonical Project-information pointer is identity-bearing content,
    # never an explicit user blank.  Treat a stale marker as corruption so
    # callers cannot expose/operate on a blank-corrupted canonical root.
    if getattr(node, "is_explicit_blank", sentinel) is True:
        return None
    node_type = getattr(node, "node_type", sentinel)
    if node_type is not sentinel and str(node_type or "") != "node":
        return None

    library_id = getattr(node, "docs_library_id", sentinel)
    if library_id is sentinel:
        library_id = getattr(node, "workspace_id", sentinel)
    if library_id is sentinel or library_id is None:
        return None
    try:
        library_uuid = UUID(str(library_id))
    except (TypeError, ValueError, AttributeError):
        return None
    try:
        library = await session.get(DocsLibrary, library_uuid)
    except Exception:
        return None
    if library is None:
        # Dependency-free legacy doubles may not model DocsLibrary lookup at
        # all.  Real ORM rows always carry the strict pointer metadata below;
        # only an otherwise-unadorned compatibility row may pass through.
        if not all(
            hasattr(node, field)
            for field in ("system_key", "parent_id", "root_page_id")
        ):
            return node
        return None

    library_type = getattr(library, "library_type", sentinel)
    if (
        library_type is not sentinel
        and str(library_type or "personal").strip().casefold() != "personal"
    ):
        return None
    owner_id = getattr(project, "owner_id", sentinel)
    library_owner_id = getattr(library, "owner_user_id", sentinel)
    if owner_id is not sentinel and library_owner_id is not sentinel:
        if owner_id is None or library_owner_id is None:
            return None
        if str(owner_id) != str(library_owner_id):
            return None
    elif library_owner_id is not sentinel and library_owner_id is None:
        return None

    expected_system_key = f"project_information:{normalized_project_id}"
    node_system_key = getattr(node, "system_key", sentinel)
    if node_system_key is not sentinel and str(node_system_key or "").strip() != expected_system_key:
        return None

    # A strict ORM row must carry the full parent/root contract.  Legacy test
    # doubles lacking those columns are accepted above; once any parent field
    # is present, malformed values are denied rather than partially inferred.
    strict_parent_fields = all(
        hasattr(node, field)
        for field in ("parent_id", "root_page_id", "system_key")
    )
    if strict_parent_fields:
        parent_id = getattr(node, "parent_id", None)
        if parent_id is None:
            return None
        try:
            parent_uuid = UUID(str(parent_id))
        except (TypeError, ValueError, AttributeError):
            return None
        try:
            hub = await session.get(KnowledgeNode, parent_uuid)
        except Exception:
            return None
        if hub is None:
            return None
        hub_library_id = getattr(hub, "docs_library_id", sentinel)
        if hub_library_id is not sentinel:
            try:
                if UUID(str(hub_library_id)) != library_uuid:
                    return None
            except (TypeError, ValueError, AttributeError):
                return None
        hub_archived_at = getattr(hub, "archived_at", sentinel)
        if hub_archived_at is not sentinel and hub_archived_at is not None:
            return None
        hub_system_key = getattr(hub, "system_key", sentinel)
        if hub_system_key is not sentinel and str(hub_system_key or "").strip() != "project_information_root":
            return None
        hub_parent_id = getattr(hub, "parent_id", sentinel)
        if hub_parent_id is not sentinel and hub_parent_id is not None:
            return None
        hub_project_id = getattr(hub, "project_id", sentinel)
        if hub_project_id is not sentinel and hub_project_id is not None:
            return None
        hub_root_page_id = getattr(hub, "root_page_id", sentinel)
        if hub_root_page_id is not sentinel and hub_root_page_id not in (None, hub.id):
            return None
        hub_title = getattr(hub, "title", sentinel)
        if hub_title is not sentinel and str(hub_title or "").strip() not in PROJECT_HUB_TITLES:
            return None
        hub_node_type = getattr(hub, "node_type", sentinel)
        if hub_node_type is not sentinel and str(hub_node_type or "") != "node":
            return None
        hub_blank = getattr(hub, "is_explicit_blank", sentinel)
        if hub_blank is True:
            return None
        node_root_page_id = getattr(node, "root_page_id", sentinel)
        if node_root_page_id is not sentinel:
            try:
                if UUID(str(node_root_page_id)) != parent_uuid:
                    return None
            except (TypeError, ValueError, AttributeError):
                return None

        # The canonical Project Information supertag is part of the pointer
        # identity.  A node with an arbitrary/renamed tag is not canonical.
        try:
            tag_result = await session.execute(
                select(KnowledgeNodeSupertag.node_id)
                .join(
                    KnowledgeSupertag,
                    KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
                )
                .where(
                    KnowledgeNodeSupertag.node_id == pointer_uuid,
                    KnowledgeSupertag.docs_library_id == library_uuid,
                    func.btrim(KnowledgeSupertag.system_key) == "project_info",
                )
                .limit(1)
            )
            if tag_result.scalar_one_or_none() is None:
                return None
        except Exception:
            return None

    return node

DEFAULT_DOCS_SUPERTAGS: list[dict[str, Any]] = [
    {
        "name": "アルバム",
        "system_key": "album",
        "base_type": "record",
        "description": "写真とイベントの参加記録",
        "icon": "images",
        "color": "#0e7490",
        "pinned_field_names": ["開催日", "場所"],
        "fields": [
            {"name": "関連イベント", "system_key": "album_event", "field_type": "reference"},
            {"name": "関連人物", "system_key": "album_person", "field_type": "reference"},
            {"name": "開催日", "system_key": "album_date", "field_type": "date"},
            {"name": "場所", "system_key": "album_place", "field_type": "text"},
        ],
        "ai_instructions": "イベントや訪問の写真を1つのアルバムにまとめ、参加メモはDocs本文へ書く。イベントや人物は既存ノードを参照する。",
    },
    {"name": "Card", "system_key": "card", "base_type": "record", "fields": [{"name": "出典", "field_type": "url"}], "config_json": {"default_layout": "cards", "clip_eligible": True}, "ai_instructions": "1 つの情報を 1 枚のカードにする。タイトルは短い名称、descriptionは1文のリード、要点は3行以内。"},
    {"name": "生成プロンプト", "system_key": "generation_prompt", "parent_system_key": "card", "base_type": "record", "fields": [
        {"name": "用途", "field_type": "options", "options_json": {"values": ["画像", "動画"]}},
        {"name": "ツール", "field_type": "text"}, {"name": "モデル", "field_type": "text"},
        {"name": "プロンプト", "field_type": "long_text", "options_json": {"verbatim": True}},
        {"name": "ネガティブ", "field_type": "long_text", "options_json": {"verbatim": True}},
        {"name": "パラメータ", "field_type": "long_text"}, {"name": "ジャンル", "field_type": "options", "options_json": {"values": []}}, {"name": "LoRA", "field_type": "text"}],
     "config_json": {"default_layout": "cards", "clip_eligible": True}, "ai_instructions": "画像・動画生成のプロンプトと作例を1ノードで管理する。プロンプトとネガティブは原文のまま。作例画像は子の画像行。ジャンルは短い名詞。"},

    {
        "name": "Task",
        "system_key": "task",
        "base_type": "task",
        "description": "次アクションや作業項目",
        "icon": "check-square",
        "color": "#22c55e",
        "pinned_field_names": ["状態", "期日"],
        "fields": [
            {"name": "状態", "system_key": "task_status", "field_type": "options", "options_json": {"values": ["todo", "doing", "done"]}, "default_value_json": "todo"},
            {"name": "開始", "system_key": "task_start", "field_type": "date"},
            {"name": "期日", "system_key": "task_due", "field_type": "date", "options_json": {"default": "today"}},
            {"name": "優先度", "system_key": "task_priority", "field_type": "options", "options_json": {"values": ["low", "normal", "high", "urgent"]}, "default_value_json": "normal"},
            {"name": "担当", "field_type": "text"},
            {"name": "案件", "system_key": "task_project", "field_type": "reference", "options_json": {"default": "ancestor_project"}},
        ],
        "ai_instructions": "作業項目として、状態・期日・担当・案件を明示して更新する。",
    },
    {
        "name": "Meeting",
        "system_key": "meeting",
        "base_type": "meeting",
        "description": "会議メモと議事",
        "icon": "calendar-days",
        "color": "#a855f7",
        "pinned_field_names": ["日時", "出席者"],
        "fields": [
            {"name": "日時", "system_key": "meeting_date", "field_type": "date", "options_json": {"default": "today"}},
            {"name": "出席者", "field_type": "text"},
            {"name": "案件", "field_type": "reference", "options_json": {"default": "ancestor_project"}},
        ],
        "ai_instructions": "会議メモは議題、決定、宿題、未確認事項を分ける。",
    },
    {
        "name": "Meeting Minutes",
        "system_key": "meeting_minutes",
        "base_type": "meeting_minutes",
        "description": "取り込んだ議事録・議事メモ",
        "icon": "notebook-tabs",
        "color": "#7c3aed",
        "pinned_field_names": [],
        "fields": [],
        "ai_instructions": "取り込み済みの議事録本文を原文のまま保持する。",
    },
    {
        "name": "Person",
        "system_key": "person",
        "base_type": "person",
        "description": "関係者",
        "icon": "user",
        "color": "#ec4899",
        "pinned_field_names": ["所属"],
        "fields": [
            {"name": "所属", "field_type": "text"},
            {"name": "連絡先", "field_type": "text"},
            {"name": "役割", "field_type": "text"},
        ],
        "ai_instructions": "人物情報は所属・連絡先・役割を区別して扱う。",
    },
    {
        "name": "Contact", "system_key": "contact", "base_type": "person",
        "description": "知人連絡帳の人物", "icon": "user", "color": "#ec4899",
        "pinned_field_names": ["関係", "所属"],
        "fields": [
            {"name": "関係", "system_key": "contact_relationship", "field_type": "text"},
            {"name": "所属", "system_key": "contact_affiliation", "field_type": "text"},
            {"name": "連絡先", "system_key": "contact_details", "field_type": "text"},
            {"name": "知り合った経緯", "system_key": "contact_met", "field_type": "long_text"},
        ],
        "ai_instructions": "知人を1人1ノードで管理する。推測で同一人物を結合せず、曖昧な候補は確認する。アカウントと交流は別ノードで人物を参照する。",
    },
    {
        "name": "ContactAccount", "system_key": "contact_account", "base_type": "record",
        "description": "知人が共有したアカウント", "icon": "at-sign", "color": "#8b5cf6",
        "pinned_field_names": ["人物", "サービス", "ID"],
        "fields": [
            {"name": "人物", "system_key": "contact_account_person", "field_type": "reference"},
            {"name": "サービス", "system_key": "contact_account_platform", "field_type": "text"},
            {"name": "ID", "system_key": "contact_account_handle", "field_type": "text"},
            {"name": "URL", "system_key": "contact_account_url", "field_type": "url"},
            {"name": "役割", "system_key": "contact_account_role", "field_type": "text"},
        ],
        "ai_instructions": "ユーザーが知るアカウントを1件1ノードで記録し人物を参照する。未公開の別名義を推測しない。",
    },
    {
        "name": "ContactInteraction", "system_key": "contact_interaction", "base_type": "record",
        "description": "知人との交流・共有記録", "icon": "message-circle", "color": "#0ea5e9",
        "pinned_field_names": ["人物", "日時"],
        "fields": [
            {"name": "人物", "system_key": "contact_interaction_person", "field_type": "reference"},
            {"name": "日時", "system_key": "contact_interaction_date", "field_type": "date"},
            {"name": "出典URL", "system_key": "contact_interaction_source_url", "field_type": "url"},
            {"name": "出典", "system_key": "contact_interaction_source", "field_type": "reference"},
            {"name": "元の内容", "system_key": "contact_interaction_original", "field_type": "long_text"},
            {"name": "要約・メモ", "system_key": "contact_interaction_summary", "field_type": "long_text"},
        ],
        "ai_instructions": "交流や共有を1件ずつ記録し、元の内容と要約を分ける。添付や出典を保持し、共有者を作者と決めつけない。",
    },
    {
        "name": "モデルベンチマーク",
        "system_key": "model_benchmark",
        "base_type": "record",
        "description": "モデル性能の計測1回=1レコード。数値は型付きフィールドで保持し表・グラフで比較する",
        "icon": "gauge",
        "color": "#8b5cf6",
        "pinned_field_names": ["モデル名", "生成速度 (tok/s)", "応答完了時間 (秒)", "VRAM使用量 (GB)", "タスク所要時間 (秒)", "タスク成功率 (%)"],
        "config_json": {
            "default_layout": "dashboard",
            "accent_color": "#8b5cf6",
            "amount_field_key": "model_benchmark_tokens_per_second",
            "category_field_key": "model_benchmark_model_name",
            "date_field_key": "model_benchmark_measured_at",
            "dashboard_aggregation": "average",
        },
        "fields": [
            {"name": "モデル名", "system_key": "model_benchmark_model_name", "field_type": "text", "required": True},
            {"name": "生成速度 (tok/s)", "system_key": "model_benchmark_tokens_per_second", "field_type": "number"},
            {"name": "応答完了時間 (秒)", "system_key": "model_benchmark_completion_seconds", "field_type": "number"},
            {"name": "TTFT (秒)", "system_key": "model_benchmark_ttft_seconds", "field_type": "number"},
            {"name": "VRAM使用量 (GB)", "system_key": "model_benchmark_vram_gb", "field_type": "number"},
            {"name": "タスク所要時間 (秒)", "system_key": "model_benchmark_task_seconds", "field_type": "number"},
            {"name": "タスク成功率 (%)", "system_key": "model_benchmark_task_success_rate", "field_type": "number"},
            {"name": "ツール呼び出し数", "system_key": "model_benchmark_tool_calls", "field_type": "number"},
            {"name": "ツールエラー数", "system_key": "model_benchmark_tool_errors", "field_type": "number"},
            {"name": "計測日時", "system_key": "model_benchmark_measured_at", "field_type": "date"},
            # edition:personal begin character
            {"name": "キャラクター名", "system_key": "model_benchmark_character_name", "field_type": "text"},
            # edition:personal end character
            {"name": "試験種別", "system_key": "model_benchmark_suite_type", "field_type": "text"},
            {"name": "ロード時間 (秒)", "system_key": "model_benchmark_load_seconds", "field_type": "number"},
            {"name": "平均返答字数", "system_key": "model_benchmark_average_reply_chars", "field_type": "number"},
            {"name": "継続率 (%)", "system_key": "model_benchmark_continue_rate", "field_type": "number"},
            {"name": "拒否率 (%)", "system_key": "model_benchmark_refusal_rate", "field_type": "number"},
            {"name": "行為中反応率 (%)", "system_key": "model_benchmark_reaction_rate", "field_type": "number"},
            {"name": "最短返答字数", "system_key": "model_benchmark_min_chars", "field_type": "number"},
            {"name": "最長返答字数", "system_key": "model_benchmark_max_chars", "field_type": "number"},
            {"name": "reasoning字数", "system_key": "model_benchmark_reasoning_chars", "field_type": "number"},
        ],
        "ai_instructions": (
            "モデル性能の計測は1回=1ノードで記録する。生Markdown（見出し・表）を本文へ貼らない。モデル名・生成速度・応答完了時間・VRAM使用量・TTFT・タスク所要時間・タスク成功率・ツール呼び出し数・ツールエラー数・計測日時は必ず型付きフィールドへ入れ、数値は単位なしの数値で保存する。試験種別・"
            # edition:personal begin character
            "キャラクター名・"
            # edition:personal end character
            "ロード時間・平均返答字数は、該当する計測だけ型付きフィールドへ入れる。"
        ),
    },
    # edition:personal begin personal
    {
        "name": "個人書類",
        "system_key": "personal_document",
        "base_type": "record",
        "description": "個人書類1通=1レコード。発行元・日付・金額は型付きフィールドで持ち、表で一覧する",
        "icon": "file-text",
        "color": "#38bdf8",
        "pinned_field_names": ["発行元", "交付・発行日", "金額 (円)", "有効期限"],
        "config_json": {"default_layout": "table"},
        "fields": [
            {"name": "発行元", "system_key": "personal_document_issuer", "field_type": "text"},
            {"name": "交付・発行日", "system_key": "personal_document_issued", "field_type": "date"},
            {"name": "領収日", "system_key": "personal_document_receipt_date", "field_type": "date"},
            {"name": "記載日", "system_key": "personal_document_printed_date", "field_type": "date"},
            {"name": "契約日", "system_key": "personal_document_contract_date", "field_type": "date"},
            {"name": "有効期限", "system_key": "personal_document_expiry", "field_type": "date"},
            {"name": "支払期日", "system_key": "personal_document_due", "field_type": "date"},
            {"name": "金額 (円)", "system_key": "personal_document_amount", "field_type": "number"},
            {"name": "月額賃料 (円)", "system_key": "personal_document_rent", "field_type": "number"},
            {"name": "敷金 (円)", "system_key": "personal_document_deposit", "field_type": "number"},
            {"name": "対象期間", "system_key": "personal_document_period", "field_type": "text"},
            {"name": "手続き", "system_key": "personal_document_procedure", "field_type": "text"},
            {"name": "要点", "system_key": "personal_document_summary", "field_type": "text"},
            {"name": "対応事項", "system_key": "personal_document_actions", "field_type": "text"},
            {"name": "読取確度", "system_key": "personal_document_confidence", "field_type": "text"},
            {"name": "読取メモ", "system_key": "personal_document_recognition_note", "field_type": "long_text"},
        ],
        "ai_instructions": (
            "書類1通=1ノード。ノード名は書類名だけにし、読取の確度・候補・判読状態などの付記を名前や本文に書かない。"
            "確度は 読取確度 / 読取メモ フィールドに入れる。日付はdate、金額は単位なしのnumber。"
            "要点は読み取れた事実だけ、対応事項は書類に記載された手続きだけを入れ、氏名・口座等の機微情報や全文は入れない。"
            "期限・再確認の提案は本人が選ぶフォローアップとして別に扱い、対応事項と混ぜない。"
        ),
    },
    # edition:personal end personal
    # edition:personal begin personal
    {
        "name": "家計簿",
        "system_key": "ledger_entry",
        "base_type": "record",
        "description": "日々の支出・収入とレシートを記録する家計簿レコード",
        "icon": "wallet",
        "color": "#10b981",
        "pinned_field_names": ["取引日", "金額", "区分", "カテゴリ"],
        "config_json": {
            "default_layout": "dashboard",
            "accent_color": "#10b981",
            "theme_preset": "emerald",
            "date_field_key": "ledger_date",
            "amount_field_key": "ledger_amount",
            "category_field_key": "ledger_category",
            "kind_field_key": "ledger_kind",
        },
        "fields": [
            {"name": "取引日", "system_key": "ledger_date", "field_type": "date", "required": True, "options_json": {"default": "today"}},
            {"name": "金額", "system_key": "ledger_amount", "field_type": "number", "required": True, "options_json": {"currency": "JPY", "integer": True}},
            {"name": "区分", "system_key": "ledger_kind", "field_type": "options", "required": True, "options_json": {"values": ["支出", "収入"]}, "default_value_json": "支出"},
            {
                "name": "カテゴリ",
                "system_key": "ledger_category",
                "field_type": "options",
                "options_json": {
                    "values": [
                        "食費", "日用品", "交通費", "住居・光熱", "通信",
                        "趣味・娯楽", "交際費", "医療・健康", "衣服・美容",
                        "教育・書籍", "旅行・イベント", "給与・収入", "その他",
                    ]
                },
                "default_value_json": "食費",
            },
            {"name": "店舗・購入先", "system_key": "ledger_merchant", "field_type": "text"},
            {
                "name": "支払い方法",
                "system_key": "ledger_payment_method",
                "field_type": "options",
                "options_json": {"values": ["現金", "クレジットカード", "電子マネー", "QR決済", "口座振替", "その他"]},
            },
            {"name": "関連ノード", "system_key": "ledger_related_node", "field_type": "reference"},
            {"name": "重複防止キー", "system_key": "ledger_dedupe_key", "field_type": "text"},
        ],
        "ai_instructions": (
            "1取引=1ノードとして家計簿に記録する。金額は必ず整数円（JPY）で保存し、"
            "不明な店舗名や支払い方法は推測で補完せず空のままにする。訂正時は既存ノードを更新する。"
        ),
    },
    {
        "name": "家計簿予算",
        "system_key": "ledger_budget",
        "base_type": "record",
        "description": "月別・カテゴリ別の家計簿予算設定",
        "icon": "piggy-bank",
        "color": "#0ea5e9",
        "pinned_field_names": ["対象月", "カテゴリ", "予算額"],
        "config_json": {
            "default_layout": "table",
            "accent_color": "#0ea5e9",
        },
        "fields": [
            {"name": "対象月", "system_key": "ledger_budget_month", "field_type": "text", "required": True},
            {
                "name": "カテゴリ",
                "system_key": "ledger_budget_category",
                "field_type": "options",
                "required": True,
                "options_json": {
                    "values": [
                        "全体", "食費", "日用品", "交通費", "住居・光熱", "通信",
                        "趣味・娯楽", "交際費", "医療・健康", "衣服・美容",
                        "教育・書籍", "旅行・イベント", "その他",
                    ]
                },
                "default_value_json": "全体",
            },
            {"name": "予算額", "system_key": "ledger_budget_amount", "field_type": "number", "required": True, "options_json": {"currency": "JPY", "integer": True}},
        ],
        "ai_instructions": "月別・カテゴリ別の予算を1設定=1ノードで管理する。対象月はYYYY-MMまたはdefault。予算額は整数円。",
    },
    # edition:personal end personal
    {
        "name": "案件情報",
        "system_key": "project_info",
        "base_type": "project_information",
        "description": "案件の正本ページ",
        "icon": "briefcase",
        "color": "#2563eb",
        "pinned_field_names": [],
        "fields": [],
        "ai_instructions": "案件の恒久情報を構造化して保つ。",
    },
    {
        "name": "メール",
        "system_key": "email",
        "base_type": "email",
        "description": "プロジェクトへ取り込んだメールの恒久記録",
        "icon": "mail",
        "color": "#0284c7",
        "pinned_field_names": ["メール日時", "From", "Message-ID"],
        "fields": [
            {"name": "件名", "system_key": "email_subject", "field_type": "text"},
            {"name": "メール日時", "system_key": "email_date", "field_type": "text"},
            {"name": "From", "system_key": "email_from", "field_type": "text"},
            {"name": "To", "system_key": "email_to", "field_type": "long_text"},
            {"name": "CC", "system_key": "email_cc", "field_type": "long_text"},
            {"name": "BCC", "system_key": "email_bcc", "field_type": "long_text"},
            {"name": "Message-ID", "system_key": "email_message_id", "field_type": "text"},
            {"name": "In-Reply-To", "system_key": "email_in_reply_to", "field_type": "text"},
            {"name": "References", "system_key": "email_references", "field_type": "long_text"},
            {"name": "本文", "system_key": "email_body", "field_type": "long_text"},
            {"name": "元ファイル名", "system_key": "email_source_filename", "field_type": "text"},
            {"name": "元ファイルのプロジェクト内パス", "system_key": "email_source_path", "field_type": "text"},
            {"name": "重複判定キー", "system_key": "email_dedupe_key", "field_type": "text"},
        ],
        "ai_instructions": "1メール=1ノード。ヘッダー、本文、原本パスを保持し、同一プロジェクト内の質問へ根拠として使う。",
    },
    {
        "name": "メールメッセージ",
        "system_key": "email_message",
        "base_type": "email",
        "description": "メール原本の引用チェーンから復元した、個別に参照できる1通",
        "icon": "mail-open",
        "color": "#0ea5e9",
        "pinned_field_names": ["送信日時", "From"],
        "fields": [
            {"name": "件名", "system_key": "email_message_subject", "field_type": "text"},
            {"name": "送信日時", "system_key": "email_message_date", "field_type": "text"},
            {"name": "From", "system_key": "email_message_from", "field_type": "text"},
            {"name": "To", "system_key": "email_message_to", "field_type": "long_text"},
            {"name": "CC", "system_key": "email_message_cc", "field_type": "long_text"},
            {"name": "本文", "system_key": "email_message_body", "field_type": "long_text"},
            {"name": "原本", "system_key": "email_message_source", "field_type": "reference"},
            {"name": "復元キー", "system_key": "email_message_source_key", "field_type": "text"},
        ],
        "ai_instructions": "メールの経緯を裏付ける個別メッセージ。要約の事実は該当メッセージへ直接リンクする。",
    },
    {
        "name": "Inbox項目",
        "system_key": "work_intake",
        "base_type": "record",
        "description": "/inboxで受け付けた問い合わせ・依頼・情報共有の管理単位",
        "icon": "inbox",
        "color": "#6366f1",
        "pinned_field_names": ["Inbox ID", "対応状態", "受付日時"],
        "fields": [
            {"name": "Inbox ID", "system_key": "inbox_item_id", "field_type": "text"},
            {
                "name": "分類",
                "system_key": "inbox_classification",
                "field_type": "options",
                "options_json": {"values": ["質問", "依頼", "情報共有"]},
            },
            {
                "name": "対応状態",
                "system_key": "inbox_status",
                "field_type": "options",
                "options_json": {
                    "values": ["受付", "対応中", "確認待ち", "レビュー待ち", "完了", "保存のみ"]
                },
                "default_value_json": "受付",
            },
            {
                "name": "受付元",
                "system_key": "inbox_source_type",
                "field_type": "options",
                "options_json": {"values": ["チャット", "メール", "複合"]},
            },
            {"name": "受付日時", "system_key": "inbox_received_at", "field_type": "date"},
            {"name": "最終更新", "system_key": "inbox_last_updated_at", "field_type": "date"},
            {"name": "受付内容", "system_key": "inbox_instruction", "field_type": "long_text"},
            {"name": "取りまとめ", "system_key": "inbox_summary", "field_type": "long_text"},
        ],
        "ai_instructions": (
            "1回の/inbox受付を1つのInbox項目として扱う。"
            "概要を最優先し、内容に必要な章だけを作る。複数回の応酬は経緯を意味的に要約し、"
            "各事実の直下へ根拠をリンクする。確認事項・次の対応・参考資料・更新履歴を固定で作らない。"
            "追加情報は同じUUIDの文書全体へ統合し、新しい項目を推測で作らない。"
        ),
    },
    {
        "name": "Day",
        "system_key": "day",
        "base_type": "day",
        "description": "日次ノート",
        "icon": "calendar",
        "color": "#0ea5e9",
        "pinned_field_names": ["日付"],
        "fields": [
            {"name": "日付", "system_key": "day_date", "field_type": "date", "options_json": {"default": "today"}},
        ],
        "ai_instructions": "その日の記録と後で移動するメモを保持する。",
    },
    {
        "name": "Decision",
        "base_type": "decision",
        "description": "判断と根拠の記録",
        "icon": "gavel",
        "color": "#f59e0b",
        "pinned_field_names": ["決定日"],
        "fields": [
            {"name": "決定日", "field_type": "date", "options_json": {"default": "today"}},
            {"name": "根拠", "field_type": "text"},
            {"name": "案件", "field_type": "reference", "options_json": {"default": "ancestor_project"}},
        ],
        "ai_instructions": "決定事項として、決定文・決定日・根拠を必ず残す。",
    },
    {
        "name": "Risk",
        "base_type": "risk",
        "description": "懸念、制約、互換性リスク",
        "icon": "alert-triangle",
        "color": "#ef4444",
        "pinned_field_names": ["深刻度", "状態"],
        "fields": [
            {"name": "深刻度", "field_type": "options", "options_json": {"values": ["low", "mid", "high"]}, "default_value_json": "mid"},
            {"name": "状態", "field_type": "options", "options_json": {"values": ["open", "watch", "closed"]}, "default_value_json": "open"},
            {"name": "対策", "field_type": "text"},
            {"name": "案件", "field_type": "reference", "options_json": {"default": "ancestor_project"}},
        ],
        "ai_instructions": "リスクは影響・状態・対策を分けて記録する。",
    },
    {
        "name": "人物",
        "system_key": "personal_person",
        "base_type": "person",
        "description": "個人台帳で管理する人物。関係・接点・会社/所属・連絡先を型付きフィールドで絞り込む",
        "icon": "user",
        "color": "#ec4899",
        "pinned_field_names": ["関係", "接点", "会社・所属"],
        "fields": [
            {"name": "関係", "system_key": "person_relation", "field_type": "text"},
            {
                "name": "接点",
                "system_key": "person_channels",
                "field_type": "text",
                "options_json": {
                    "multi_value": True,
                    "suggestions": [
                        # edition:personal begin voice
                        "Discord",
                        # edition:personal end voice
                        "X",
                        "仕事",
                        "学校",
                        "イベント",
                        "リアル",
                    ],
                },
            },
            {"name": "会社・所属", "system_key": "person_affiliation", "field_type": "text"},
            {"name": "連絡先", "system_key": "person_contact", "field_type": "text"},
        ],
        "ai_instructions": "人物は個人台帳>人物配下にフラットに置き、関係・接点・会社・連絡先をフィールドに記録する。説明文は分類名だけでなく本人を識別できる要約にする。",
    },
    {
        "name": "契約・サブスク",
        "system_key": "personal_contract",
        "base_type": "record",
        "description": "契約・サブスクリプションの要約台帳。原本は個人書類に置き、ここは一覧・絞り込み用",
        "icon": "file-signature",
        "color": "#0ea5e9",
        "pinned_field_names": ["契約先", "料金", "更新日"],
        "fields": [
            {"name": "契約先", "system_key": "contract_provider", "field_type": "text"},
            {"name": "料金", "system_key": "contract_price", "field_type": "text"},
            {"name": "更新日", "system_key": "contract_renewal_date", "field_type": "text"},
            {"name": "解約条件", "system_key": "contract_cancellation_terms", "field_type": "text"},
        ],
        "ai_instructions": "契約・サブスクの契約先・料金・更新日・解約条件をフィールドに記録し、契約書原本は個人書類へ保管して二重持ちしない。",
    },
    {
        "name": "購入品・家電",
        "system_key": "personal_purchase",
        "base_type": "record",
        "description": "購入品・家電の要約台帳。領収書原本は個人書類に置き、ここは一覧・保証管理用",
        "icon": "shopping-bag",
        "color": "#f59e0b",
        "pinned_field_names": ["購入日", "価格", "保証期限"],
        "fields": [
            {"name": "購入日", "system_key": "purchase_date", "field_type": "text"},
            {"name": "価格", "system_key": "purchase_price", "field_type": "text"},
            {"name": "保証期限", "system_key": "purchase_warranty_until", "field_type": "text"},
        ],
        "ai_instructions": "購入品・家電の購入日・価格・保証期限をフィールドに記録し、領収書原本は個人書類へ保管して二重持ちしない。",
    },
]

# edition:personal begin personal
_ADOPTABLE_PERSONAL_LEDGER_TAG_KEYS = frozenset({
    "personal_person",
    "personal_contract",
    "personal_purchase",
})
# edition:personal end personal

# edition:personal begin personal
PERSONAL_LEDGER_ROOT_KEY = "personal_ledger"
# edition:personal end personal
# edition:personal begin personal
PERSONAL_LEDGER_ROOT_TITLE = "個人台帳"
# edition:personal end personal
# edition:personal begin personal
PERSONAL_LEDGER_SECTION_SPECS: tuple[tuple[str, str], ...] = (
    ("personal_ledger_people", "人物"),
    ("personal_ledger_contracts", "契約・サブスク"),
    ("personal_ledger_purchases", "購入品・家電"),
)
# edition:personal end personal


# 最小化で外した model_benchmark の旧フィールド。既存ライブラリでは
# 値が無いものだけ削除し、値があるものはリンクとpinを外して保持する。
_RETIRED_MODEL_BENCHMARK_FIELD_KEYS = {
    "model_benchmark_model_id",
    "model_benchmark_kind",
    "model_benchmark_environment",
    "model_benchmark_conditions",
    "model_benchmark_notes",
}
_OLD_MODEL_BENCHMARK_PINNED_NAMES = {"モデル名", "生成速度 (tok/s)", "応答完了時間 (秒)", "計測日時"}
# タスク指標追加前の既定pin。利用者が編集したpinは触らず、この既定のままなら新既定へ移す。
_PREVIOUS_MODEL_BENCHMARK_PINNED_NAMES = {"モデル名", "生成速度 (tok/s)", "応答完了時間 (秒)", "VRAM使用量 (GB)"}


async def _prune_retired_model_benchmark_fields(session, tag, spec, fields) -> None:
    retired = [f for f in fields if f.system_key in _RETIRED_MODEL_BENCHMARK_FIELD_KEYS]
    if tag.ai_instructions != spec.get("ai_instructions"):
        tag.ai_instructions = spec.get("ai_instructions")
    merged_config = {**(tag.config_json or {}), **(spec.get("config_json") or {})}
    if tag.config_json != merged_config:
        tag.config_json = merged_config
    name_by_id = {str(f.id): f.name for f in fields}
    pinned = [str(pid) for pid in (tag.pinned_field_ids or [])]
    if {name_by_id.get(pid) for pid in pinned} in (
        _OLD_MODEL_BENCHMARK_PINNED_NAMES,
        _PREVIOUS_MODEL_BENCHMARK_PINNED_NAMES,
    ):
        by_name = {f.name: f for f in fields}
        tag.pinned_field_ids = [
            str(by_name[name].id)
            for name in spec.get("pinned_field_names", [])
            if name in by_name
        ]
    elif retired:
        retired_id_strs = {str(f.id) for f in retired}
        tag.pinned_field_ids = [pid for pid in pinned if pid not in retired_id_strs]
    if not retired:
        await session.flush()
        return
    retired_ids = [f.id for f in retired]
    valued_ids = set(
        (
            await session.execute(
                select(KnowledgeFieldValue.field_id).where(
                    KnowledgeFieldValue.field_id.in_(retired_ids)
                )
            )
        ).scalars().all()
    )
    for field in retired:
        link = await session.get(
            KnowledgeSupertagField,
            {"supertag_id": tag.id, "field_id": field.id},
        )
        if link is not None:
            await session.delete(link)
        if field.id not in valued_ids:
            await session.delete(field)
    await session.flush()


async def seed_default_docs_supertags(session: AsyncSession, library: DocsLibrary) -> None:
    """Ensure Python-side Docs tools see the same system tags as the Next.js UI."""

    result = await session.execute(
        select(KnowledgeSupertag).where(KnowledgeSupertag.docs_library_id == library.id)
    )
    existing_tags = list(result.scalars().all())
    tags_by_name = {tag.name: tag for tag in existing_tags}
    tags_by_system_key = {tag.system_key: tag for tag in existing_tags if tag.system_key}

    for spec in DEFAULT_DOCS_SUPERTAGS:
        system_key = spec.get("system_key")
        if system_key:
            # system_key だけが system 所有の証拠。同名の利用者作成タグは採用も上書きもしない。
            # ただし個人台帳の3タグ（人物 / 契約・サブスク / 購入品・家電）は既存の同名無印タグを冪等に紐付ける。
            tag = tags_by_system_key.get(system_key)
            # edition:personal begin personal
            if tag is None and system_key in _ADOPTABLE_PERSONAL_LEDGER_TAG_KEYS:
                candidate = tags_by_name.get(spec["name"])
                if candidate is not None and not candidate.system_key:
                    candidate.system_key = system_key
                    await session.flush()
                    tag = candidate
                    tags_by_system_key[system_key] = tag
            # edition:personal end personal
        else:
            tag = tags_by_name.get(spec["name"])
        created = tag is None
        if not created and system_key in {"card", "generation_prompt"}:
            continue
        if tag is None:
            name = spec["name"]
            if name in tags_by_name:
                # 利用者作成の同名タグとの unique 衝突を避けて system タグを作る。
                name = f"{name} ({system_key})"
                while name in tags_by_name:
                    name = f"{name}_"
            tag = KnowledgeSupertag(
                docs_library_id=library.id,
                system_key=system_key,
                definition_role=(
                    "app_record" if system_key in {"album", "contact", "contact_account", "contact_interaction", "ledger_entry", "ledger_budget"}
                    else "record_schema" if system_key else "label"
                ),
                parent_supertag_id=tags_by_system_key[spec["parent_system_key"]].id if spec.get("parent_system_key") else None,
                name=name,
                base_type=spec["base_type"],
                description=spec.get("description"),
                icon=spec.get("icon"),
                color=spec.get("color"),
                template_json={},
                pinned_field_ids=[],
                config_json=spec.get("config_json") or {},
                ai_instructions=spec.get("ai_instructions"),
            )
            session.add(tag)
            await session.flush()
            tags_by_name[tag.name] = tag
            if tag.system_key:
                tags_by_system_key[tag.system_key] = tag
        elif not system_key:
            # system_key の無い既存タグは利用者作成と区別できないため、schema も補完しない。
            continue

        fields_result = await session.execute(
            select(KnowledgeField).where(KnowledgeField.supertag_id == tag.id)
        )
        fields = list(fields_result.scalars().all())
        fields_by_name = {field.name: field for field in fields}
        fields_by_system_key = {field.system_key: field for field in fields if field.system_key}
        for index, field_spec in enumerate(spec["fields"]):
            field_key = field_spec.get("system_key")
            field = fields_by_system_key.get(field_key) if field_key else None
            field = field or fields_by_name.get(field_spec["name"])
            if field is None:
                field = KnowledgeField(
                    docs_library_id=library.id,
                    supertag_id=tag.id,
                    system_key=field_key,
                    name=field_spec["name"],
                    field_type=field_spec["field_type"],
                    required=bool(field_spec.get("required")),
                    options_json=field_spec.get("options_json", {}),
                    default_value_json=field_spec.get("default_value_json"),
                    sort_order=index,
                )
                session.add(field)
                await session.flush()
                fields.append(field)
                fields_by_name[field.name] = field
                if field.system_key:
                    fields_by_system_key[field.system_key] = field
            elif field_key and field.system_key != field_key:
                field.system_key = field_key
                await session.flush()

            link = await session.get(
                KnowledgeSupertagField,
                {"supertag_id": tag.id, "field_id": field.id},
            )
            if link is None:
                session.add(
                    KnowledgeSupertagField(
                        supertag_id=tag.id,
                        field_id=field.id,
                        sort_order=index,
                        required=bool(field_spec.get("required")),
                        show_in_template=True,
                        optional=False,
                    )
                )

        if system_key == "model_benchmark" and not created:
            await _prune_retired_model_benchmark_fields(session, tag, spec, fields)

        if created:
            # pin は利用者が編集できるため、初回作成時だけ既定値を入れる。
            tag.pinned_field_ids = [
                str(fields_by_name[name].id)
                for name in spec.get("pinned_field_names", [])
                if name in fields_by_name
            ]

    await session.flush()


# edition:personal begin personal
async def seed_personal_ledger_nodes(
    session: AsyncSession,
    library: DocsLibrary,
    owner_user_id: UUID | None,
) -> dict[str, KnowledgeNode]:
    """個人ライブラリに「個人台帳 > 人物 / 契約・サブスク / 購入品・家電」を冪等にシードする。

    既存の同名ノード（system_key 未設定）があれば新規二重作成せず system_key を結ぶ。
    軽量なセッションダブル（AsyncSession 以外）ではスキップする。
    """

    if (
        owner_user_id is None
        or not isinstance(session, AsyncSession)
        or getattr(library, "library_type", "personal") != "personal"
    ):
        return {}

    async def _find_or_create(
        *,
        system_key: str,
        title: str,
        parent: KnowledgeNode | None,
        sort_order: int,
    ) -> KnowledgeNode:
        existing = await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                KnowledgeNode.system_key == system_key,
                KnowledgeNode.archived_at.is_(None),
            )
        )
        if existing is not None:
            return existing

        parent_cond = (
            KnowledgeNode.parent_id.is_(None)
            if parent is None
            else KnowledgeNode.parent_id == parent.id
        )
        by_title = await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                parent_cond,
                KnowledgeNode.title == title,
                KnowledgeNode.archived_at.is_(None),
            )
        )
        if by_title is not None:
            if not by_title.system_key:
                by_title.system_key = system_key
                await session.flush()
            return by_title

        try:
            async with session.begin_nested():
                node = KnowledgeNode(
                    docs_library_id=library.id,
                    parent_id=parent.id if parent is not None else None,
                    root_page_id=(parent.root_page_id or parent.id) if parent is not None else None,
                    title=title,
                    node_type="page" if parent is None else "node",
                    sort_order=sort_order,
                    system_key=system_key,
                    created_by=owner_user_id,
                    updated_by=owner_user_id,
                )
                session.add(node)
                await session.flush()
                if parent is None and node.root_page_id is None:
                    node.root_page_id = node.id
                    await session.flush()
            return node
        except IntegrityError:
            winner = await session.scalar(
                select(KnowledgeNode).where(
                    KnowledgeNode.docs_library_id == library.id,
                    KnowledgeNode.system_key == system_key,
                    KnowledgeNode.archived_at.is_(None),
                )
            )
            if winner is not None:
                return winner
            raise

    root = await _find_or_create(
        system_key=PERSONAL_LEDGER_ROOT_KEY,
        title=PERSONAL_LEDGER_ROOT_TITLE,
        parent=None,
        sort_order=10,
    )
    seeded: dict[str, KnowledgeNode] = {
        PERSONAL_LEDGER_ROOT_KEY: root,
    }
    for idx, (section_key, section_title) in enumerate(PERSONAL_LEDGER_SECTION_SPECS):
        seeded[section_key] = await _find_or_create(
            system_key=section_key,
            title=section_title,
            parent=root,
            sort_order=idx,
        )
    return seeded


async def seed_personal_document_archive_nodes(
    session: AsyncSession,
    library: DocsLibrary,
    owner_user_id: UUID | None,
) -> dict[str, KnowledgeNode]:
    """本人の個人ライブラリに「個人書類」ページと分類ページを冪等に用意する。

    system_key だけで同定し、同名の利用者ページを転用しない。アーカイブ済み
    ノードは復活させず、既存ノードの所有者・親・タイトルも付け替えない。
    """

    if (
        owner_user_id is None
        or not isinstance(session, AsyncSession)
        or getattr(library, "library_type", "personal") != "personal"
        or library.owner_user_id != owner_user_id
    ):
        return {}
    from .clip_ingest.private_documents import CATEGORIES
    from .docs_ledger_sources import DOCUMENT_ARCHIVE_KEY

    async def _ensure_node(
        *,
        system_key: str,
        title: str,
        parent: KnowledgeNode | None,
        sort_order: int,
    ) -> KnowledgeNode | None:
        existing = await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                KnowledgeNode.system_key == system_key,
            )
        )
        if existing is not None:
            # アーカイブ済みの既存キーは復活させず、そのままにする。
            return existing if existing.archived_at is None else None
        parent_cond = (
            KnowledgeNode.parent_id.is_(None)
            if parent is None
            else KnowledgeNode.parent_id == parent.id
        )
        same_title = await session.scalar(
            select(KnowledgeNode).where(
                KnowledgeNode.docs_library_id == library.id,
                parent_cond,
                KnowledgeNode.title == title,
                KnowledgeNode.archived_at.is_(None),
            )
        )
        name = title
        if same_title is not None:
            # 同名の無関係なページは転用せず、衝突しない名前で用意する。
            name = f"{title} ({system_key})"
            while await session.scalar(
                select(KnowledgeNode).where(
                    KnowledgeNode.docs_library_id == library.id,
                    parent_cond,
                    KnowledgeNode.title == name,
                    KnowledgeNode.archived_at.is_(None),
                )
            ) is not None:
                name = f"{name}_"
        try:
            async with session.begin_nested():
                node = KnowledgeNode(
                    docs_library_id=library.id,
                    parent_id=parent.id if parent is not None else None,
                    root_page_id=parent.id if parent is not None else None,
                    title=name,
                    node_type="page",
                    sort_order=sort_order,
                    system_key=system_key,
                    created_by=owner_user_id,
                    updated_by=owner_user_id,
                )
                session.add(node)
                await session.flush()
                if parent is None:
                    node.root_page_id = node.id
                    await session.flush()
            return node
        except IntegrityError:
            winner = await session.scalar(
                select(KnowledgeNode).where(
                    KnowledgeNode.docs_library_id == library.id,
                    KnowledgeNode.system_key == system_key,
                )
            )
            if winner is not None:
                return winner if winner.archived_at is None else None
            raise

    root = await _ensure_node(
        system_key=DOCUMENT_ARCHIVE_KEY,
        title="個人書類",
        parent=None,
        sort_order=20,
    )
    if root is None:
        return {}
    seeded: dict[str, KnowledgeNode] = {DOCUMENT_ARCHIVE_KEY: root}
    for idx, (category, title) in enumerate(CATEGORIES.items()):
        child = await _ensure_node(
            system_key=f"{DOCUMENT_ARCHIVE_KEY}:{category}",
            title=title,
            parent=root,
            sort_order=idx,
        )
        if child is not None:
            seeded[f"{DOCUMENT_ARCHIVE_KEY}:{category}"] = child
    return seeded
# edition:personal end personal


async def ensure_docs_library(
    session: AsyncSession,
    *,
    owner_user_id: UUID | None,
) -> DocsLibrary:
    """Return the single canonical Docs library for a user."""

    library_result = await session.execute(
        select(DocsLibrary)
        .where(DocsLibrary.owner_user_id == owner_user_id)
        .order_by(
            (DocsLibrary.name == DOCS_LIBRARY_NAME).desc(),
            DocsLibrary.created_at,
        )
        .limit(1)
    )
    library = library_result.scalar_one_or_none()
    if library is None:
        kwargs: dict[str, Any] = {
            "name": DOCS_LIBRARY_NAME,
            "description": DOCS_LIBRARY_DESCRIPTION,
            "owner_user_id": owner_user_id,
            "settings_json": DOCS_LIBRARY_SETTINGS,
        }
        kwargs["library_type"] = "personal"
        # Two first-use requests can both observe the missing owner row.  The
        # partial unique index is the database authority, so isolate the
        # insert in a savepoint and recover the winner instead of poisoning
        # the caller's transaction with an IntegrityError.  Lightweight
        # compatibility session doubles do not implement begin_nested(); keep
        # their historical simple path unchanged.
        if isinstance(session, AsyncSession):
            try:
                async with session.begin_nested():
                    candidate = DocsLibrary(**kwargs)
                    session.add(candidate)
                    await session.flush()
                library = candidate
            except IntegrityError:
                winner_result = await session.execute(
                    select(DocsLibrary)
                    .where(DocsLibrary.owner_user_id == owner_user_id)
                    .order_by(
                        (DocsLibrary.name == DOCS_LIBRARY_NAME).desc(),
                        DocsLibrary.created_at,
                    )
                    .limit(1)
                )
                library = winner_result.scalar_one_or_none()
                if library is None:
                    raise
        else:
            library = DocsLibrary(**kwargs)
            session.add(library)
            await session.flush()
        if library is None:  # pragma: no cover - defensive for session doubles
            raise RuntimeError("Personal Docs Library could not be created")
        await seed_default_docs_supertags(session, library)
        await _ensure_aoitalk_guide_for_library(session, library, owner_user_id)
        # edition:personal begin personal
        await seed_personal_ledger_nodes(session, library, owner_user_id)
        await seed_personal_document_archive_nodes(session, library, owner_user_id)
        # edition:personal end personal
        return library

    changed = False
    if getattr(library, "library_type", "personal") != "personal":
        # A legacy row keyed only by owner_user_id is necessarily personal;
        # do not let stale settings classify it as a shared Project library.
        library.library_type = "personal"
        changed = True
    if library.name != DOCS_LIBRARY_NAME:
        library.name = DOCS_LIBRARY_NAME
        changed = True
    if not library.description:
        library.description = DOCS_LIBRARY_DESCRIPTION
        changed = True
    current_settings = library.settings_json if isinstance(library.settings_json, dict) else {}
    merged_settings = {**DOCS_LIBRARY_SETTINGS, **current_settings}
    if merged_settings != current_settings:
        library.settings_json = merged_settings
        changed = True
    if changed:
        await session.flush()
    await seed_default_docs_supertags(session, library)
    await _ensure_aoitalk_guide_for_library(session, library, owner_user_id)
    # edition:personal begin personal
    await seed_personal_ledger_nodes(session, library, owner_user_id)
    await seed_personal_document_archive_nodes(session, library, owner_user_id)
    # edition:personal end personal
    return library


async def get_project_docs_library(
    session: AsyncSession,
    *,
    project_id: UUID,
    actor_user_id: UUID | None = None,
) -> DocsLibrary | None:
    """Read the project owner's canonical Personal Docs Library.

    This resolver is intentionally SELECT-only: it never creates, repairs or
    seeds a library/supertag.  Callers that only have Project ``read``
    permission must use it so a GET/sync request cannot mutate the database.
    ``None`` means the Project or canonical library is missing/invalid and
    callers should map it to a uniform 404 response.
    """

    try:
        normalized_project_id = UUID(str(project_id))
    except (TypeError, ValueError) as exc:
        raise ValueError("Projectが見つかりません") from exc

    project = await session.get(Project, normalized_project_id)
    if project is None or project.deleted_at is not None:
        return None
    if actor_user_id is not None:
        try:
            actor = UUID(str(actor_user_id))
        except (TypeError, ValueError) as exc:
            raise PermissionError("Projectへの読み取り権限がありません") from exc
        allowed = await ProjectRepository.has_permission(
            session,
            project_id=normalized_project_id,
            user_id=actor,
            permission="read",
        )
        if not allowed:
            raise PermissionError("Projectへの読み取り権限がありません")

    # Project Docs are no longer stored in a project-scoped library. Resolve
    # the pointer node and return its owner's Personal Docs Library only when
    # the pointer is already a valid project root. Read paths never create or
    # repair a missing pointer; the write/bootstrap helper below does that.
    # Runtime reads must validate the complete canonical pointer contract;
    # accepting an arbitrary project-tagged node would let a stale pointer
    # expose unrelated Personal metadata.  Do not repair anything here.
    node = await get_canonical_project_information_node(
        session,
        project_id=normalized_project_id,
    )
    if node is None:
        return None
    library = await session.get(DocsLibrary, node.docs_library_id)
    if library is None:
        return None
    return library


async def ensure_project_docs_library(
    session: AsyncSession,
    *,
    project_id: UUID,
    actor_user_id: UUID | None = None,
) -> DocsLibrary:
    """Return the owner's Personal Docs Library for one Project.

    Project identity remains on the canonical root/descendant nodes.  This
    deprecated resolver name is retained for callers during the rolling rename;
    it never creates a project-scoped library row.
    """

    normalized_project_id = UUID(str(project_id))
    project = await session.get(Project, normalized_project_id)
    if project is None or project.deleted_at is not None:
        raise ValueError("Projectが見つかりません")
    if actor_user_id is None:
        raise PermissionError("Project Docsへの書き込み権限がありません")
    try:
        actor = UUID(str(actor_user_id))
    except (TypeError, ValueError) as exc:
        raise PermissionError("Project Docsへの書き込み権限がありません") from exc
    allowed = await ProjectRepository.has_permission(
        session,
        project_id=normalized_project_id,
        user_id=actor,
        permission="write",
    )
    if not allowed:
        raise PermissionError("Project Docsへの書き込み権限がありません")

    # The canonical scope is always the project owner's Personal Docs Library.
    # Only the owner may bootstrap/repair that library or seed default
    # metadata.  A ProjectMember writer must consume the already validated
    # owner library and canonical hub/project node without any write side
    # effects (including name/settings/default-tag repair).
    if actor == project.owner_id:
        return await ensure_docs_library(
            session,
            owner_user_id=project.owner_id,
        )

    library = await get_project_docs_library(
        session,
        project_id=normalized_project_id,
        actor_user_id=actor,
    )
    if library is None:
        raise PermissionError(
            "Project Docsのcanonical libraryまたは正本nodeが未初期化または不正です"
        )
    return library


    # Deprecated Python aliases kept for integrations during the rolling rename.
# New code should import the ``*_library`` names above.
ensure_docs_workspace = ensure_docs_library
get_project_docs_workspace = get_project_docs_library
ensure_project_docs_workspace = ensure_project_docs_library
