"""LLM / runtime tools for conversational work rules ("仕事のルール").

Exposes:
- ``propose_work_rule``: save a work rule change immediately (add/update/delete) and attach a confirmed card
- ``list_work_rules``: list active confirmed work rules
- ``undo_last_work_rule``: revert the most recently confirmed work-rule change

Strictly disallowed in character mode (when ``persona().custom_instructions_allowed(...)``
is False).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from src.memory.database import get_database_manager
from src.services.project_context import get_runtime_project_context
from src.services.turn_context import get_turn_context
from src.services.work_rule_service import (
    WorkRuleError,
    confirm_proposal,
    create_proposal,
    is_character_mode_blocked,
    list_active_work_rules,
    undo_last_work_rule as _undo_last_work_rule_service,
)
from src.tools.core import tool

logger = logging.getLogger(__name__)


def _resolve_user_and_session() -> tuple[str, str | None, str | None]:
    turn = get_turn_context()
    user_id = str(getattr(turn, "user_id", None) or "").strip()
    session_id = str(getattr(turn, "session_id", None) or "").strip() or None
    project_id = str(getattr(turn, "project_id", None) or "").strip() or None
    if not project_id:
        runtime_project = get_runtime_project_context() or {}
        if isinstance(runtime_project, dict):
            project_id = str(runtime_project.get("id") or "").strip() or None
    return user_id, session_id, project_id


def _character_mode_error_if_blocked() -> dict[str, Any] | None:
    turn = get_turn_context()
    character_name = getattr(turn, "character_name", None)
    config = None
    if character_name:
        try:
            from src.config import Config

            config = Config()
        except Exception:
            config = None
    if is_character_mode_blocked(config=config, character_name=character_name):
        return {
            "success": False,
            "error": "character_mode_disallowed",
            "message": "現在の会話モードでは仕事のルールの提案・変更は利用できません。",
        }
    return None


@tool
async def propose_work_rule(
    rule_text: str = "",
    operation: str = "add",
    target_rule_id: Optional[str] = None,
    scope_kind: Optional[str] = None,
    project_id: Optional[str] = None,
    file_type: Optional[str] = None,
    work_type: Optional[str] = None,
    storage_path: Optional[str] = None,
    naming_pattern: Optional[str] = None,
    dedupe_topic: Optional[str] = None,
    ambiguity_note: Optional[str] = None,
) -> dict[str, Any]:
    """会話で決まった仕事のルール（追加・変更・削除）をその場で保存し、返事の下に確定済みカードを出す。

    今後も続けて守ってほしいルール（保存先・命名規則・出力形式・進め方など）を本人が言った時に
    確認を求めず呼び出す。今回限りの指示には使わない。
    既存ルールと重なる新規保存は自動で更新（update）として保存される。
    変更（update）・削除（delete）は先に list_work_rules で対象IDを調べて target_rule_id に渡す。

    Args:
        rule_text: 保存する日本語のルール文面。delete の場合は省略可。
        operation: "add"（追加）, "update"（変更）, "delete"（削除）のいずれか。
        target_rule_id: update / delete 時の対象ルール ID（list_work_rules で確認）。
        scope_kind: 適用範囲。"global"（全体）, "project"（プロジェクト）, "file_type"（ファイル種別）, "work_type"（作業種別）。
        project_id: scope_kind="project" の対象プロジェクト ID（省略時は選択中プロジェクトを使用）。
        file_type: scope_kind="file_type" や特定ファイル向けの拡張子・種別（例: "pdf", "md", "xlsx"）。
        work_type: scope_kind="work_type" 向けの作業種別（例: "議事録", "レポート"）。
        storage_path: 保存先フォルダの相対パス（例: "docs/minutes", "reports/pdf"）。
        naming_pattern: 命名規則パターン（例: "YYYY-MM-DD_{title}.md"）。
        dedupe_topic: 重複検出用のトピック名（省略時は自動推定）。
        ambiguity_note: 適用範囲や保存先にあいまいな点がある場合、一番ありそうな方で保存した上で残す短いメモ。
    """
    blocked = _character_mode_error_if_blocked()
    if blocked is not None:
        return blocked

    user_id, session_id, default_project_id = _resolve_user_and_session()
    if not user_id:
        return {
            "success": False,
            "error": "user_context_missing",
            "message": "ユーザー情報が取得できないため、仕事のルールを保存できませんでした。",
        }

    resolved_project_id = project_id
    if str(scope_kind or "").strip().lower() == "project" and not resolved_project_id:
        resolved_project_id = default_project_id

    db = get_database_manager()
    if not db.is_initialized:
        return {
            "success": False,
            "error": "database_unavailable",
            "message": "データベースが利用できないため、仕事のルールを保存できませんでした。",
        }

    try:
        async with await db.get_session() as session:
            proposal = await create_proposal(
                session,
                user_id,
                rule_text=rule_text,
                operation=operation,
                target_rule_id=target_rule_id,
                scope_kind=scope_kind,
                project_id=resolved_project_id,
                file_type=file_type,
                work_type=work_type,
                storage_path=storage_path,
                naming_pattern=naming_pattern,
                dedupe_topic=dedupe_topic,
                ambiguity_note=ambiguity_note,
                session_id=session_id,
                show_in_conversation=True,
            )
            confirmed = await confirm_proposal(session, user_id, str(proposal["proposal_id"]))
            await session.commit()
    except WorkRuleError as exc:
        return {"success": False, "error": type(exc).__name__, "message": str(exc)}
    except Exception as exc:
        logger.warning("propose_work_rule failed", exc_info=True)
        return {"success": False, "error": "internal_error", "message": str(exc)}

    confirmed_proposal = confirmed["proposal"]
    confirmation_text = str(confirmed.get("confirmation_text") or "仕事のルールを保存しました。")
    return {
        "success": True,
        "proposal_id": confirmed_proposal["proposal_id"],
        "operation": confirmed_proposal["operation"],
        "rule": confirmed["rule"],
        "message": f"{confirmation_text} カードが返事の下に出ます。取り消す時は undo_last_work_rule を使います。",
    }


@tool
async def list_work_rules(
    scope_kind: Optional[str] = None,
    project_id: Optional[str] = None,
    file_type: Optional[str] = None,
    work_type: Optional[str] = None,
) -> dict[str, Any]:
    """現在有効な仕事のルール一覧を取得する。

    Args:
        scope_kind: 絞り込み用の適用範囲（"global" / "project" / "file_type" / "work_type"）。
        project_id: 絞り込み用のプロジェクト ID。
        file_type: 絞り込み用のファイル種別。
        work_type: 絞り込み用の作業種別。
    """
    blocked = _character_mode_error_if_blocked()
    if blocked is not None:
        return blocked

    user_id, _, _ = _resolve_user_and_session()
    if not user_id:
        return {"success": False, "error": "user_context_missing", "rules": [], "total": 0}

    db = get_database_manager()
    if not db.is_initialized:
        return {"success": False, "error": "database_unavailable", "rules": [], "total": 0}

    try:
        async with await db.get_session() as session:
            rules = await list_active_work_rules(
                session,
                user_id,
                scope_kind=scope_kind,
                project_id=project_id,
                file_type=file_type,
                work_type=work_type,
            )
    except Exception as exc:
        logger.warning("list_work_rules failed", exc_info=True)
        return {"success": False, "error": "internal_error", "message": str(exc), "rules": [], "total": 0}

    return {"success": True, "rules": rules, "total": len(rules)}


@tool
async def undo_last_work_rule() -> dict[str, Any]:
    """直前に確定した仕事のルールの変更（追加・更新・削除）を元に戻す。"""
    blocked = _character_mode_error_if_blocked()
    if blocked is not None:
        return blocked

    user_id, _, _ = _resolve_user_and_session()
    if not user_id:
        return {
            "success": False,
            "error": "user_context_missing",
            "message": "ユーザー情報が取得できないため、取り消しを実行できませんでした。",
        }

    db = get_database_manager()
    if not db.is_initialized:
        return {
            "success": False,
            "error": "database_unavailable",
            "message": "データベースが利用できないため、取り消しを実行できませんでした。",
        }

    try:
        async with await db.get_session() as session:
            result = await _undo_last_work_rule_service(session, user_id)
            await session.commit()
    except WorkRuleError as exc:
        return {"success": False, "error": type(exc).__name__, "message": str(exc)}
    except Exception as exc:
        logger.warning("undo_last_work_rule failed", exc_info=True)
        return {"success": False, "error": "internal_error", "message": str(exc)}

    return {"success": True, **result}


WORK_RULE_TOOLS = (
    propose_work_rule,
    list_work_rules,
    undo_last_work_rule,
)
