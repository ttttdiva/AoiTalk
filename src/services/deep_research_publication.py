"""Commit only server-owned, terminal research output to its original chat."""

from __future__ import annotations

import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..memory.conversation_repository import (
    ConversationMessageAuthorizationRejected,
    ConversationMessageIdempotencyConflict,
    ConversationRepository,
    ConversationWriteAuthorizationError,
    chat_surface_condition,
)
from ..memory.models import ConversationMessage, ConversationSession, Project
from .deep_research_service import (
    DEEP_RESEARCH_ERROR_MESSAGES,
    TERMINAL_STATUSES,
    DeepResearchJob,
    DeepResearchManager,
)


class PublicationError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def _final_text(job: DeepResearchJob) -> str:
    if job.status not in TERMINAL_STATUSES or not job.completed_at:
        raise PublicationError(409, "research_pending", "調査結果はまだ確定していません。")
    if job.status == "completed":
        return job.report_markdown or "Deep Researchは完了しましたが、レポート本文が空でした。"
    if job.status == "cancelled":
        return "Deep Researchはキャンセルされました。"
    # The job owner's raw provider errors may be unsafe in a shared conversation.
    if job.status == "interrupted" or job.error_code == "process_restarted":
        return "Deep Researchは中断されました。\n\n実行プロセスが再起動されたため、調査を完了できませんでした。"
    reason = DEEP_RESEARCH_ERROR_MESSAGES.get(job.error_code or "", "原因不明のエラー")
    return f"Deep Researchに失敗しました。\n\n{reason}"


async def publish_report(
    manager: DeepResearchManager,
    *,
    job_id: str,
    actor: str,
    actor_role: str,
    session_id: UUID,
    client_request_id: str,
) -> dict:
    if not actor:
        raise PublicationError(403, "scope_denied", "本人を確認できません。")
    try:
        canonical_id = str(UUID(job_id))
    except ValueError as exc:
        raise PublicationError(404, "job_not_found", "調査ジョブが見つかりません。") from exc
    request_key = DeepResearchManager._idempotency_key_hash(actor, client_request_id)
    result_key = "deep-research:" + canonical_id

    async def read_result() -> tuple[str | None, str, str, str]:
        # JSON jobs are private server state. Never use the HTTP polling
        # projection, which deliberately strips their idempotency evidence.
        job = await asyncio.to_thread(manager.get_job, canonical_id, user_id=actor)
        if not job or job.id != canonical_id or job.user_id != actor or job.actor_user_id != actor:
            raise PublicationError(404, "job_not_found", "調査ジョブが見つかりません。")
        identity = job.metadata.get("_idempotency")
        if (job.session_id != str(session_id) or not isinstance(identity, dict)
                or identity.get("key_hash") != request_key):
            raise PublicationError(403, "scope_denied", "元の依頼と会話を確認できません。")
        return job.project_id, job.query, job.status, _final_text(job)

    denied = PublicationError(403, "scope_denied", "会話への書き込みが許可されていません。")
    conflict = PublicationError(409, "research_changed", "元の依頼または結果が変更されました。")
    try:
        snapshot = await read_result()
        project, query, state, content = snapshot
        project_id = UUID(project) if project else None
        repo = ConversationRepository()
        if not await repo.user_has_session_write_access(str(session_id), actor):
            raise denied

        async def check_locked(db: AsyncSession) -> bool:
            # Follow the repository's Project -> Session -> Message lock order.
            # Raise rather than return False: replays must also recheck scope.
            if project_id is not None:
                found = await db.scalar(
                    select(Project.id).where(Project.id == project_id, Project.deleted_at.is_(None)).with_for_update()
                )
                if found is None:
                    raise denied
            bound = await db.scalar(
                select(ConversationSession.id).where(
                    ConversationSession.id == session_id,
                    ConversationSession.project_id == project_id,
                    ConversationSession.deleted_at.is_(None),
                    chat_surface_condition(),
                ).with_for_update()
            )
            if bound is None:
                raise denied
            source = await db.scalar(
                select(ConversationMessage).where(
                    ConversationMessage.session_id == session_id,
                    ConversationMessage.client_message_id == client_request_id,
                    ConversationMessage.sender_id == actor,
                    ConversationMessage.role == "user",
                    ConversationMessage.deleted_at.is_(None),
                    ConversationMessage.is_active_branch.is_(True),
                ).with_for_update()
            )
            if source is None or source.content.strip() != query:
                raise conflict
            existing = await db.scalar(
                select(ConversationMessage).where(
                    ConversationMessage.session_id == session_id,
                    ConversationMessage.client_message_id == result_key,
                )
            )
            if existing is not None and (
                existing.deleted_at is not None or not existing.is_active_branch
                or (existing.message_metadata or {}).get("deep_research_job_id") != canonical_id
                or (existing.message_metadata or {}).get("deep_research_status") != state
            ):
                raise conflict
            if await read_result() != snapshot:
                raise conflict
            return True

        # Use the same session serialization, ACL recheck, encrypted fields,
        # timeline linkage, activity counters and replay rules as normal chat.
        saved = await repo.add_message(
            session_id=str(session_id),
            role="assistant",
            content=content,
            metadata={
                "client_message_id": result_key,
                "deep_research_job_id": canonical_id,
                "deep_research_status": state,
                "deep_research": True,
            },
            sender_id=actor,
            actor_user_id=actor,
            actor_role=actor_role,
            authorize_in_transaction=check_locked,
        )
        return {
            "success": True,
            "session_id": str(session_id),
            "job_id": canonical_id,
            "message_id": str(saved.id),
            "replayed": bool(getattr(saved, "_idempotency_replayed", False)),
        }
    except PublicationError:
        raise
    except (ConversationWriteAuthorizationError, ConversationMessageAuthorizationRejected) as exc:
        raise denied from exc
    except ConversationMessageIdempotencyConflict as exc:
        raise conflict from exc
    except Exception as exc:
        raise PublicationError(503, "publish_unavailable", "会話への保存結果を確認できません。") from exc
