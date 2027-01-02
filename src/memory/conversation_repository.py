"""
Conversation Session Repository

Provides CRUD operations for conversation sessions and messages.
Used for managing chat history with PostgreSQL persistence.
"""

import copy
from contextvars import ContextVar
import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any, Union, Awaitable, Callable
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import case, select, update, delete, desc, and_, or_, func
from sqlalchemy.orm import load_only, selectinload
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

from .models import (
    ConversationSession,
    ConversationMessage,
    ConversationParticipant,
    AgentExecutionBinding,
    Project,
    ProjectMember,
)
from .conversation_sync_receipts import conversation_message_sync_fingerprint_expression
from .database import get_database_manager
from .conversation_titles import update_title_in_transaction
from ..features import Features
from ..persona_slot import current as current_persona
from ..services.project_permissions import has_effective_project_permission
from ..services.agent_automation_events import record_chat_message_event


logger = logging.getLogger(__name__)

# Recovery can protect per-operation session cleanup without changing the
# repository instance or the ordinary session ownership contract.
_session_close_handler: ContextVar[Callable[[Callable[[], Awaitable[None]]], Awaitable[None]] | None] = ContextVar(
    "conversation_session_close_handler", default=None
)


# Only set for the current assistant report task. Keep Job/Step fencing in
# the message transaction without changing A's post_assistant_message contract.
_aoidots_report_authorizer: ContextVar[Callable[[AsyncSession], Awaitable[bool]] | None] = ContextVar(
    "aoidots_report_authorizer", default=None
)


async def _close_owned_session(session: AsyncSession) -> None:
    handler = _session_close_handler.get()
    if handler is None:
        await session.close()
    else:
        await handler(session.close)


class ConversationMessageIdempotencyConflict(ValueError):
    """A retry reused a client id with different message identity/content."""


class ConversationWriteAuthorizationError(PermissionError):
    """The actor lost write access before the locked message insert."""


class ConversationMessageAuthorizationRejected(PermissionError):
    """A server-side in-transaction authorization refused the message insert."""


class ConversationSessionCreateConflict(ValueError):
    """A client creation key cannot be replayed for this request."""


_CLIENT_CREATE_CONTEXT_KEY = "_client_session_creation"
_CLIENT_CREATE_NAMESPACE_NAME = "urn:aoitalk:client-session:v1"
# edition:personal begin personal
_CLIENT_CREATE_NAMESPACE_NAME = "https://github.com/ttttdiva/41_AoiTalk/client-session/v1"
# edition:personal end personal
_CLIENT_CREATE_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, _CLIENT_CREATE_NAMESPACE_NAME)


def client_session_uuid(user_id: str, client_session_id: str) -> uuid.UUID:
    """Scope a native local UUID to its authenticated owner, never a raw PK."""
    return uuid.uuid5(
        _CLIENT_CREATE_NAMESPACE,
        f"{uuid.UUID(str(user_id))}:{uuid.UUID(str(client_session_id))}",
    )


def _monotonic_activity(value):
    """Advance activity without allowing an older concurrent writer to regress it."""
    return case(
        (ConversationSession.last_activity.is_(None), value),
        (ConversationSession.last_activity < value, value),
        else_=ConversationSession.last_activity,
    )


def parse_participant_timestamp(value: Any) -> Optional[datetime]:
    """Parse an ISO8601/datetime value into naive UTC for comparisons."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return (
            value.astimezone(timezone.utc).replace(tzinfo=None)
            if value.tzinfo is not None
            else value
        )
    try:
        normalized = str(value).strip()
        if normalized.endswith("Z"):
            normalized = f"{normalized[:-1]}+00:00"
        parsed = datetime.fromisoformat(normalized)
    except (TypeError, ValueError):
        return None
    return (
        parsed.astimezone(timezone.utc).replace(tzinfo=None)
        if parsed.tzinfo is not None
        else parsed
    )


def format_participant_timestamp(value: Any) -> Optional[str]:
    """Serialize a timestamp as explicit UTC ISO8601 (``Z`` suffix)."""
    parsed = parse_participant_timestamp(value)
    if parsed is None:
        return None
    return parsed.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def participant_for_user(
    session: Any,
    user_id: Optional[str],
    *,
    joined_only: bool = True,
) -> Optional[ConversationParticipant]:
    """Return the already-loaded user participant row without triggering lazy IO."""
    actor = str(user_id or "").strip()
    if not actor or session is None:
        return None
    loaded = getattr(session, "__dict__", {}).get("participants")
    if not loaded:
        return None
    for participant in loaded:
        if (
            getattr(participant, "participant_type", None) == "user"
            and str(getattr(participant, "participant_id", "") or "") == actor
            and (not joined_only or getattr(participant, "status", None) == "joined")
        ):
            return participant
    return None


def _is_session_owner(session: Any, user_id: Optional[str]) -> bool:
    actor = str(user_id or "").strip()
    if not actor:
        return True
    return str(getattr(session, "user_id", "") or "") == actor


def viewer_last_read_at(
    session: Any,
    user_id: Optional[str] = None,
) -> Optional[datetime]:
    """Return the effective read fence for ``user_id``.

    The session column holds the owner's read fence for compatibility with
    single-owner chats and existing sync queries.  Non-owner participants read
    exclusively from their own ``conversation_participants.participant_metadata``
    so one member reading never clears another member's unread state.
    """
    if _is_session_owner(session, user_id):
        owner_read = parse_participant_timestamp(getattr(session, "last_read_at", None))
        participant = participant_for_user(session, user_id)
        meta = getattr(participant, "participant_metadata", None) if participant is not None else None
        meta_read = (
            parse_participant_timestamp(meta.get("last_read_at"))
            if isinstance(meta, dict)
            else None
        )
        if owner_read is None:
            return meta_read
        if meta_read is None:
            return owner_read
        return max(owner_read, meta_read)

    participant = participant_for_user(session, user_id)
    if participant is None:
        return None
    meta = getattr(participant, "participant_metadata", None)
    if not isinstance(meta, dict):
        return None
    return parse_participant_timestamp(meta.get("last_read_at"))


def viewer_pin_state(
    session: Any,
    user_id: Optional[str] = None,
) -> tuple[bool, Optional[datetime], Optional[datetime]]:
    """Return ``(is_pinned, pinned_at, pin_updated_at)`` for ``user_id``."""
    if _is_session_owner(session, user_id):
        return (
            bool(getattr(session, "is_pinned", False)),
            parse_participant_timestamp(getattr(session, "pinned_at", None)),
            parse_participant_timestamp(getattr(session, "pin_updated_at", None)),
        )
    participant = participant_for_user(session, user_id)
    if participant is None:
        return (False, None, None)
    meta = getattr(participant, "participant_metadata", None)
    if not isinstance(meta, dict):
        return (False, None, None)
    return (
        bool(meta.get("is_pinned", False)),
        parse_participant_timestamp(meta.get("pinned_at")),
        parse_participant_timestamp(meta.get("pin_updated_at")),
    )


def viewer_participant_updated_at(
    session: Any,
    user_id: Optional[str] = None,
) -> Optional[datetime]:
    """Return the viewer participant row's ``updated_at`` when loaded."""
    if _is_session_owner(session, user_id):
        return None
    participant = participant_for_user(session, user_id)
    if participant is None:
        return None
    return parse_participant_timestamp(getattr(participant, "updated_at", None))


def project_session_dict_for_viewer(
    payload: Dict[str, Any],
    session: Any,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Overlay per-user read and pin state onto a serialized session dict."""
    is_pinned, pinned_at, pin_updated_at = viewer_pin_state(session, user_id)
    read_at = viewer_last_read_at(session, user_id)
    payload["is_pinned"] = is_pinned
    payload["pinned_at"] = format_participant_timestamp(pinned_at)
    payload["pin_updated_at"] = format_participant_timestamp(pin_updated_at)
    payload["last_read_at"] = format_participant_timestamp(read_at)
    return payload


def chat_surface_condition():
    """Only ordinary conversations appear in the character and agent lists."""
    surface = ConversationSession.context["surface"].as_string()
    return or_(surface.is_(None), surface.not_in(("aoidots", "chat")))


def exclude_work_chats():
    """Work chats have their own API. Keep legacy sessions without a surface and the AoiDots desk."""
    return ConversationSession.context["surface"].as_string().is_distinct_from("chat")


CHAT_MODES = ("agent", "character")


def chat_mode_condition(mode: Optional[str]):
    """Chat mode filter: ``character`` = persona conversations, ``agent`` = all others.

    ``None`` keeps every session (the historical, unfiltered list).
    """
    if mode is None:
        return None
    if mode not in CHAT_MODES:
        raise ValueError(f"unknown chat mode: {mode}")
    return current_persona().chat_mode_condition(mode)


class ConversationRepository:
    """Repository for conversation session operations"""
    
    def __init__(self, session: Optional[AsyncSession] = None):
        """Initialize repository
        
        Args:
            session: Optional AsyncSession, if None will get from manager
        """
        self._session = session
    
    async def _get_session(self) -> AsyncSession:
        """Get database session"""
        if self._session:
            return self._session
        db_manager = get_database_manager()
        return await db_manager.get_session()

    async def _find_previous_active_non_root_session(
        self,
        session: AsyncSession,
        *,
        user_id: str | list[str],
        character_name: str,
        exclude_session_id: uuid.UUID | None = None,
    ) -> uuid.UUID | None:
        """Pick the previous active session."""

        conditions = [
            ConversationSession.user_id == user_id,
            ConversationSession.character_name == character_name,
            ConversationSession.is_active.is_(True),
            ConversationSession.deleted_at.is_(None),
            exclude_work_chats(),
        ]
        if exclude_session_id is not None:
            conditions.append(ConversationSession.id != exclude_session_id)
        candidates = (
            await session.execute(
                select(ConversationSession.id)
                .where(*conditions)
                .order_by(
                    desc(
                        func.coalesce(
                            ConversationSession.last_activity,
                            ConversationSession.session_start,
                        )
                    ).nullslast(),
                    desc(ConversationSession.session_start).nullslast(),
                    desc(ConversationSession.id),
                )
                .limit(128)
                .with_for_update()
            )
        ).scalars().all()
        return candidates[0] if candidates else None

    async def _assert_locked_message_write_access(
        self,
        session: AsyncSession,
        session_row: ConversationSession,
        *,
        actor_user_id: str,
        actor_role: Optional[str] = None,
    ) -> None:
        """Re-check ACL after the conversation row lock is acquired.

        The API route performs an early visibility/write check, but a role or
        project-membership revocation can race that check.  Lock the relevant
        project/membership/participant rows in the same transaction as the
        message INSERT so a concurrent revoke cannot commit between the ACL
        decision and persistence.
        """

        actor_text = str(actor_user_id or "").strip()
        if not actor_text:
            raise ConversationWriteAuthorizationError("conversation write denied")

        if session_row.project_id:
            try:
                actor_uuid = uuid.UUID(actor_text)
            except (TypeError, ValueError, AttributeError) as exc:
                raise ConversationWriteAuthorizationError(
                    "conversation project write denied"
                ) from exc
            project_result = await session.execute(
                select(Project.owner_id)
                .where(
                    Project.id == session_row.project_id,
                    Project.deleted_at.is_(None),
                )
                .with_for_update()
            )
            project_row = project_result.one_or_none()
            member_result = await session.execute(
                select(ProjectMember.permissions)
                .where(
                    and_(
                        ProjectMember.project_id == session_row.project_id,
                        ProjectMember.user_id == actor_uuid,
                    )
                )
                .with_for_update()
            )
            member_permissions = member_result.scalar_one_or_none()
            if project_row is None or not has_effective_project_permission(
                user_id=actor_uuid,
                user_role=actor_role,
                project_owner_id=project_row[0],
                member_permissions=member_permissions,
                permission="write",
            ):
                raise ConversationWriteAuthorizationError(
                    "conversation project write denied"
                )

        # Owners and global admins can write an unbound conversation without a
        # participant row, but project-bound sessions still passed the durable
        # project existence/ACL check above.
        if str(session_row.user_id or "") == actor_text or str(
            actor_role or ""
        ).strip().lower() == "admin":
            return

        participant_result = await session.execute(
            select(ConversationParticipant.role)
            .where(
                and_(
                    ConversationParticipant.session_id == session_row.id,
                    ConversationParticipant.participant_type == "user",
                    ConversationParticipant.participant_id == actor_text,
                    ConversationParticipant.status == "joined",
                )
            )
            .with_for_update()
        )
        participant_role = participant_result.scalar_one_or_none()
        if participant_role not in {"owner", "admin", "member"}:
            raise ConversationWriteAuthorizationError("conversation write denied")
    
    # ─── Session CRUD ───────────────────────────────────────────────────

    async def create_client_session(
        self,
        *,
        client_session_id: str,
        user_id: str,
        character_name: str,
        request_payload: Dict[str, Any],
        display_name: str = "",
        project_id: Optional[str] = None,
        app_id: Optional[str] = None,
        app_target_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
        first_message: Optional[str] = None,
        character_display_name: str = "",
        initial_message: Optional[Dict[str, str]] = None,
        authorize: Optional[
            Callable[[AsyncSession, ConversationSession], Awaitable[None]]
        ] = None,
        initialize_agent: Optional[
            Callable[[AsyncSession, ConversationSession], Awaitable[None]]
        ] = None,
    ) -> tuple[ConversationSession, Optional[str]]:
        """Atomically initialize or replay a native local conversation.

        The session PK arbitrates concurrent requests in PostgreSQL. No row
        becomes visible before its participant, route and greeting commit.
        Only the winning INSERT changes active-session lifecycle metadata.
        A soft-deleted row remains a tombstone and is never resurrected.
        """
        if self._session is not None:
            raise ValueError("Client session creation must own its transaction")
        session_id = client_session_uuid(user_id, client_session_id)
        fingerprint = hashlib.sha256(
            json.dumps(
                request_payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        ).hexdigest()
        initial_context = copy.deepcopy(context) if isinstance(context, dict) else {}
        initial_context[_CLIENT_CREATE_CONTEXT_KEY] = {
            "version": 1, "request_sha256": fingerprint,
        }
        greeting_id = uuid.uuid5(session_id, "initial-greeting")
        initial_user_message_id = None
        initial_user_message_client_id = None
        initial_user_message_content = None
        if isinstance(initial_message, dict):
            initial_user_message_client_id = str(
                initial_message.get("client_message_id") or ""
            ).strip()
            initial_user_message_content = str(
                initial_message.get("content") or ""
            )
            if initial_user_message_client_id and initial_user_message_content:
                initial_user_message_id = uuid.uuid5(
                    session_id,
                    f"initial-user-message:{initial_user_message_client_id}",
                )
        session = await self._get_session()
        try:
            async with session.begin():
                # Match the canonical Project -> Session order before any
                # FK/row lock on the new conversation can be acquired.
                if project_id:
                    await session.execute(
                        select(Project.id)
                        .where(Project.id == uuid.UUID(project_id))
                        .with_for_update()
                    )
                inserted = await session.scalar(
                    postgresql_insert(ConversationSession)
                    .values(
                        id=session_id, user_id=user_id,
                        character_name=character_name, title="", is_active=True,
                        message_count=0, context=initial_context,
                        project_id=uuid.UUID(project_id) if project_id else None,
                        app_id=uuid.UUID(app_id) if app_id else None,
                        app_target_id=uuid.UUID(app_target_id) if app_target_id else None,
                        agent_id=uuid.UUID(agent_id) if agent_id else None,
                        development_status="working" if app_id else None,
                    )
                    .on_conflict_do_nothing(index_elements=[ConversationSession.id])
                    .returning(ConversationSession.id)
                )
                created = await session.scalar(
                    select(ConversationSession)
                    .where(ConversationSession.id == session_id)
                    .with_for_update()
                )
                if created is None:
                    raise ConversationSessionCreateConflict("Creation key unavailable")
                receipt = (
                    created.context.get(_CLIENT_CREATE_CONTEXT_KEY)
                    if isinstance(created.context, dict) else None
                )
                if (
                    str(created.user_id) != str(user_id)
                    or created.deleted_at is not None
                    or not isinstance(receipt, dict)
                    or receipt.get("version") != 1
                    or receipt.get("request_sha256") != fingerprint
                ):
                    raise ConversationSessionCreateConflict("Creation key conflict")
                if inserted is not None:
                    previous_id = await self._find_previous_active_non_root_session(
                        session,
                        user_id=user_id,
                        character_name=character_name,
                        exclude_session_id=session_id,
                    )
                    if previous_id is not None:
                        await session.execute(
                            update(ConversationSession)
                            .where(ConversationSession.id == previous_id)
                            .values(is_active=False)
                        )
                    session.add(ConversationParticipant(
                        session_id=session_id, participant_type="user",
                        participant_id=user_id, display_name=display_name,
                        role="owner", status="joined", auto_respond=False,
                        participant_metadata={},
                    ))
                    if first_message:
                        message = ConversationMessage(
                            id=greeting_id, session_id=session_id, role="assistant",
                            content=first_message, sender_type="character",
                            sender_id=character_name,
                            sender_display_name=character_display_name,
                            parent_message_id=None, branch_index=0,
                            is_active_branch=True, message_metadata={},
                        )
                        session.add(message)
                        created.message_count = 1
                        created.last_activity = datetime.utcnow()
                        created.development_status = "waiting_for_user"
                        if Features.autonomous_agent_runtime():
                            await record_chat_message_event(session, message, created)
                    if initial_user_message_id is not None:
                        user_message = ConversationMessage(
                            id=initial_user_message_id,
                            session_id=session_id,
                            role="user",
                            content=initial_user_message_content,
                            message_metadata={
                                "client_message_id": initial_user_message_client_id,
                            },
                            client_message_id=initial_user_message_client_id,
                            sender_type="user",
                            sender_id=user_id,
                            sender_display_name=display_name,
                            parent_message_id=greeting_id if first_message else None,
                            branch_index=0,
                            is_active_branch=True,
                        )
                        session.add(user_message)
                        created.message_count = int(created.message_count or 0) + 1
                        created.last_activity = datetime.utcnow()
                        created.development_status = "working"
                        if Features.autonomous_agent_runtime():
                            await record_chat_message_event(session, user_message, created)
                    await session.flush()
                # Load the API projection before commit. There is no follow-up
                # refresh/new connection after the durable transaction commits.
                created = await session.scalar(
                    select(ConversationSession)
                    .options(selectinload(ConversationSession.participants))
                    .where(ConversationSession.id == session_id)
                )
                if authorize is not None:
                    # A replay may refer to a session moved since its original
                    # creation. Authorize its current scope before exposing it.
                    await authorize(session, created)
                if inserted is not None and initialize_agent is not None:
                    await initialize_agent(session, created)
                greeting = await session.scalar(
                    select(ConversationMessage).where(
                        ConversationMessage.id == greeting_id,
                        ConversationMessage.session_id == session_id,
                        ConversationMessage.deleted_at.is_(None),
                    )
                )
                greeting_content = greeting.content if greeting else None
                initial_user_payload = None
                if initial_user_message_id is not None:
                    initial_user_message = await session.scalar(
                        select(ConversationMessage).where(
                            ConversationMessage.id == initial_user_message_id,
                            ConversationMessage.session_id == session_id,
                            ConversationMessage.deleted_at.is_(None),
                        )
                    )
                    if initial_user_message is not None:
                        initial_user_payload = initial_user_message.to_dict()
                setattr(created, "_initial_user_message", initial_user_payload)
                logger.info(
                    "client_session_create phase=commit_begin session_id=%s", session_id,
                )
            logger.info(
                "client_session_create phase=commit_complete session_id=%s", session_id,
            )
            return created, greeting_content
        finally:
            logger.info(
                "client_session_create phase=close_begin session_id=%s", session_id,
            )
            await _close_owned_session(session)
            logger.info(
                "client_session_create phase=close_complete session_id=%s", session_id,
            )
    
    async def create_session(
        self,
        user_id: Union[str, List[str]],
        character_name: str,
        title: str = '',
        project_id: Optional[str] = None,
        app_id: Optional[str] = None,
        app_target_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        development_status: Optional[str] = None,
        owner_participant: Optional[Dict[str, Any]] = None,
        initialize_agent: Optional[
            Callable[[AsyncSession, ConversationSession], Awaitable[None]]
        ] = None,
        deactivate_previous: bool = False,
    ) -> ConversationSession:
        """Create a new conversation session
        
        Args:
            user_id: User ID (username or UUID string)
            character_name: Character name for this session
            title: Optional title for the session
            project_id: Optional project ID to associate with this session
            
        Returns:
            Created ConversationSession
        """
        session = await self._get_session()
        try:
            if deactivate_previous:
                previous_id = await self._find_previous_active_non_root_session(
                    session,
                    user_id=user_id,
                    character_name=character_name,
                )
                if previous_id is not None:
                    await session.execute(
                        update(ConversationSession)
                        .where(ConversationSession.id == previous_id)
                        .values(is_active=False)
                    )
            new_session = ConversationSession(
                user_id=user_id,
                character_name=character_name,
                title=title,
                is_active=True,
                message_count=0,
                project_id=uuid.UUID(project_id) if project_id else None,
                app_id=uuid.UUID(app_id) if app_id else None,
                app_target_id=uuid.UUID(app_target_id) if app_target_id else None,
                agent_id=uuid.UUID(agent_id) if agent_id else None,
                development_status=development_status if app_id else None,
            )
            session.add(new_session)
            await session.flush()
            if owner_participant:
                session.add(
                    ConversationParticipant(
                        session_id=new_session.id,
                        participant_type="user",
                        participant_id=str(owner_participant["participant_id"]),
                        display_name=str(owner_participant.get("display_name") or ""),
                        role=str(owner_participant.get("role") or "owner"),
                        status=str(owner_participant.get("status") or "joined"),
                        auto_respond=False,
                        participant_metadata={},
                    )
                )
            if initialize_agent is not None:
                await initialize_agent(session, new_session)
            await session.commit()
            await session.refresh(new_session)
            return new_session
        except Exception as e:
            await session.rollback()
            raise e
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def fork_session(
        self,
        source_session_id: str,
        source_message_id: str,
        *,
        user_id: str,
        title: str | None = None,
        copy_state=None,
    ) -> ConversationSession:
        """指定メッセージまでの経路を独立した会話セッションへ複製する。

        ``copy_state(session, source, forked, pairs)`` は同じトランザクション内で
        (元の発言, 複製した発言) の組を受け取り、発言に紐づく状態を写す。
        """

        session = await self._get_session()
        try:
            source_uuid = uuid.UUID(source_session_id)
            message_uuid = uuid.UUID(source_message_id)
            source = await session.scalar(
                select(ConversationSession)
                .options(
                    selectinload(ConversationSession.participants),
                    selectinload(ConversationSession.execution_bindings),
                )
                .where(
                    ConversationSession.id == source_uuid,
                    ConversationSession.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if source is None:
                raise ValueError("Source session not found")


            target = await session.get(ConversationMessage, message_uuid)
            if target is None or target.session_id != source_uuid:
                raise ValueError("Fork message does not belong to the source session")

            path: list[ConversationMessage] = []
            cursor: ConversationMessage | None = target
            visited: set[uuid.UUID] = set()
            while cursor is not None:
                if cursor.id in visited or cursor.session_id != source_uuid:
                    raise ValueError("Conversation branch is invalid")
                visited.add(cursor.id)
                path.append(cursor)
                cursor = (
                    await session.get(ConversationMessage, cursor.parent_message_id)
                    if cursor.parent_message_id
                    else None
                )
            path.reverse()

            inherited_title = str(source.title or "新しい会話").strip()
            fork_title = (title or f"{inherited_title}（フォーク）").strip()[:200]
            inherited_context = copy.deepcopy(source.context or {})
            # The fork has its own explicit name (or stable fork suffix), not
            # the source session's replaceable generated fallback.
            inherited_context["title_generation"] = {"source": "manual"}
            inherited_context.pop("llm_provider_state", None)
            # A fork has a new active branch and must not inherit a provider
            # process continuation handle from the source conversation.
            inherited_context.pop("cli_native_sessions", None)
            forked = ConversationSession(
                id=uuid.uuid4(),
                user_id=user_id,
                character_name=source.character_name,
                title=fork_title,
                message_count=len(path),
                context=inherited_context,
                # summary はfork地点より後の内容を含み得るため、祖先履歴から再生成する。
                current_summary="",
                is_active=True,
                project_id=source.project_id,
                app_id=source.app_id,
                app_target_id=source.app_target_id,
                agent_id=source.agent_id,
                agent_binding_updated_at=source.agent_binding_updated_at,
                parent_session_id=source.id,
                forked_from_message_id=target.id,
                is_group_chat=bool(source.is_group_chat),
                group_character_names=copy.deepcopy(source.group_character_names or []),
                rp_settings=copy.deepcopy(source.rp_settings or {}),
            )
            session.add(forked)
            await session.flush()

            # Preserve the latest immutable Agent/Revision snapshot for the
            # fork.  The session identity remains the same Agent while each
            # fork owns its own audit row; no provider continuation handles
            # are copied.
            source_bindings = list(source.execution_bindings or [])
            if source_bindings and forked.agent_id is not None:
                source_binding = max(
                    source_bindings,
                    key=lambda item: (
                        item.created_at or datetime.min,
                        str(item.id),
                    ),
                )
                try:
                    fork_created_by = uuid.UUID(str(user_id))
                except (TypeError, ValueError, AttributeError):
                    fork_created_by = None
                from ..services.conversation_agent_service import (
                    AgentExecutionBindingSnapshot,
                    _snapshot_hash,
                )

                fork_binding = AgentExecutionBinding(
                    session_id=forked.id,
                    agent_id=source_binding.agent_id,
                    agent_revision_id=source_binding.agent_revision_id,
                    revision_version=source_binding.revision_version,
                    display_name=source_binding.display_name,
                    mission=source_binding.mission,
                    responsibility_summary=source_binding.responsibility_summary,
                    operational_instructions=source_binding.operational_instructions,
                    capability_ceiling_json=copy.deepcopy(
                        source_binding.capability_ceiling_json or []
                    ),
                    route_snapshot=copy.deepcopy(source_binding.route_snapshot or {}),
                    revision_content_hash=source_binding.revision_content_hash,
                    snapshot_hash="0" * 64,
                    created_by=fork_created_by,
                )
                fork_snapshot = AgentExecutionBindingSnapshot(
                    binding_id=None,
                    session_id=str(forked.id),
                    agent_id=str(source_binding.agent_id),
                    agent_revision_id=str(source_binding.agent_revision_id),
                    revision_version=int(source_binding.revision_version or 0),
                    display_name=source_binding.display_name or "",
                    mission=source_binding.mission or "",
                    responsibility_summary=source_binding.responsibility_summary or "",
                    operational_instructions=source_binding.operational_instructions or "",
                    capability_ceiling=tuple(source_binding.capability_ceiling_json or []),
                    route_snapshot=copy.deepcopy(source_binding.route_snapshot or {}),
                    revision_content_hash=source_binding.revision_content_hash,
                )
                fork_binding.snapshot_hash = _snapshot_hash(fork_snapshot)
                session.add(fork_binding)

            has_owner = False
            for participant in source.participants or []:
                if (
                    participant.participant_type == "user"
                    and str(participant.participant_id) != user_id
                ):
                    continue
                session.add(
                    ConversationParticipant(
                        session_id=forked.id,
                        participant_type=participant.participant_type,
                        participant_id=(
                            user_id
                            if participant.participant_type == "user"
                            else participant.participant_id
                        ),
                        display_name=participant.display_name,
                        role=(
                            "owner"
                            if participant.participant_type == "user"
                            else participant.role
                        ),
                        status="joined",
                        auto_respond=bool(participant.auto_respond),
                        participant_metadata=copy.deepcopy(
                            participant.participant_metadata or {}
                        ),
                    )
                )
                has_owner = has_owner or participant.participant_type == "user"

            if not has_owner:
                session.add(
                    ConversationParticipant(
                        session_id=forked.id,
                        participant_type="user",
                        participant_id=user_id,
                        display_name="",
                        role="owner",
                        status="joined",
                        auto_respond=False,
                        participant_metadata={},
                    )
                )

            copied_ids: dict[uuid.UUID, uuid.UUID] = {}
            pairs: list[tuple[ConversationMessage, ConversationMessage]] = []
            for source_message in path:
                new_id = uuid.uuid4()
                copied_ids[source_message.id] = new_id
                metadata = copy.deepcopy(source_message.message_metadata or {})
                metadata.pop("reactions", None)
                metadata.pop("agent_run_id", None)
                metadata.pop("context_snapshot", None)
                metadata.pop("context_manifest", None)
                metadata.pop("memory_selection_observation", None)
                metadata["fork_source_message_id"] = str(source_message.id)
                copied_message = ConversationMessage(
                    id=new_id,
                    session_id=forked.id,
                    role=source_message.role,
                    content=source_message.content,
                    message_metadata=metadata,
                    sender_type=source_message.sender_type,
                    sender_id=source_message.sender_id,
                    sender_display_name=source_message.sender_display_name,
                    created_at=source_message.created_at,
                    token_count=source_message.token_count,
                    parent_message_id=(
                        copied_ids.get(source_message.parent_message_id)
                        if source_message.parent_message_id
                        else None
                    ),
                    branch_index=0,
                    is_active_branch=True,
                )
                session.add(copied_message)
                pairs.append((source_message, copied_message))
                if Features.autonomous_agent_runtime():
                    await record_chat_message_event(session, copied_message, forked)

            if copy_state is not None:
                await copy_state(session, source, forked, pairs)
            await session.commit()
            await session.refresh(forked)
            return forked
        except Exception:
            await session.rollback()
            raise
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def get_session_by_id(
        self,
        session_id: str,
        with_messages: bool = False,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> Optional[ConversationSession]:
        """Get session by ID
        
        Args:
            session_id: Session UUID string
            with_messages: If True, eagerly load messages
            
        Returns:
            ConversationSession or None
        """
        try:
            session_uuid = uuid.UUID(session_id)
        except ValueError:
            return None
        session = await self._get_session()
        try:
            conditions = [ConversationSession.id == session_uuid, exclude_work_chats()]
            if not include_deleted:
                conditions.append(ConversationSession.deleted_at.is_(None))

            query = select(ConversationSession).where(and_(*conditions))
            options = [selectinload(ConversationSession.participants)]
            if with_messages:
                options.append(selectinload(ConversationSession.messages))
            query = query.options(*options)
            if for_update:
                query = query.with_for_update()
            
            result = await session.execute(query)
            row = result.scalar_one_or_none()
            return row
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def get_user_sessions(
        self,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
        include_inactive: bool = True,
        project_id: Optional[str] = None,
        app_id: Optional[str] = None,
        exclude_work_sessions: bool = False,
        chat_mode: Optional[str] = None,
    ) -> List[ConversationSession]:
        """Get sessions for a user

        Args:
            user_id: User ID or list of visible user IDs
            limit: Max number of sessions to return
            offset: Offset for pagination
            include_inactive: Include inactive sessions
            project_id: Optional filter by project ID
                       - None: all sessions
                       - "": only sessions without project_id (NULL)
                       - "<uuid>": sessions with that specific project_id
            chat_mode: Optional ``agent`` / ``character`` filter by the
                       session character's type (see ``chat_mode_condition``)
            
        Returns:
            List of ConversationSession
        """
        session = await self._get_session()
        try:
            user_ids = [user_id] if isinstance(user_id, str) else list(user_id)
            participant_session_ids = (
                select(ConversationParticipant.session_id)
                .where(
                    and_(
                        ConversationParticipant.participant_type == "user",
                        ConversationParticipant.participant_id.in_(user_ids),
                        ConversationParticipant.status == "joined",
                    )
                )
                .scalar_subquery()
            )
            conditions = [
                or_(
                    ConversationSession.user_id.in_(user_ids),
                    ConversationSession.id.in_(participant_session_ids),
                ),
                ConversationSession.deleted_at.is_(None)  # ソフトデリートされていないもののみ
            ]
            if exclude_work_sessions:
                conditions.append(ConversationSession.context["job_work_session"].as_string().is_(None))
                conditions.append(chat_surface_condition())
            else:
                conditions.append(exclude_work_chats())
            
            # Handle project_id filtering
            if project_id is not None:
                if project_id == "":
                    # Empty string means: only sessions without project_id
                    conditions.append(ConversationSession.project_id.is_(None))
                else:
                    # Specific project_id
                    conditions.append(ConversationSession.project_id == uuid.UUID(project_id))
            # If project_id is None, don't add any project filter (return all)

            if app_id is not None:
                conditions.append(ConversationSession.app_id == uuid.UUID(app_id))

            mode_condition = chat_mode_condition(chat_mode)
            if mode_condition is not None:
                conditions.append(mode_condition)

            query = select(ConversationSession).where(and_(*conditions)).options(
                selectinload(ConversationSession.participants)
            )
            
            if not include_inactive:
                query = query.where(ConversationSession.is_active == True)
            
            # Keep the Python API ordering identical to the frontend BFF:
            # durable activity, then session start, then a stable id tie-break.
            activity_order = desc(
                func.coalesce(
                    ConversationSession.last_activity,
                    ConversationSession.session_start,
                )
            ).nullslast()
            query = query.order_by(
                desc(ConversationSession.is_pinned),
                activity_order,
                desc(ConversationSession.session_start).nullslast(),
                desc(ConversationSession.id),
            )
            query = query.limit(limit).offset(offset)
            
            result = await session.execute(query)
            rows = list(result.scalars().all())
            return rows
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def last_visible_messages(self, session_ids: list[uuid.UUID]) -> dict[uuid.UUID, ConversationMessage]:
        """One indexed lookup per readable session, in a single round trip."""
        if not session_ids:
            return {}
        message = ConversationMessage
        latest = (
            select(message.id)
            .where(
                message.session_id == ConversationSession.id,
                message.deleted_at.is_(None),
                message.is_active_branch.is_not(False),
                message.role.in_(("user", "assistant")),
                message._content != "",
            )
            .order_by(message.created_at.desc(), message.id.desc())
            .limit(1)
            .correlate(ConversationSession)
            .scalar_subquery()
        )
        session = await self._get_session()
        try:
            rows = await session.scalars(
                select(message)
                .options(load_only(message.session_id, message._content))
                .where(message.id.in_(select(latest).where(ConversationSession.id.in_(session_ids))))
            )
            return {row.session_id: row for row in rows}
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def get_sessions_by_project(
        self,
        project_id: str,
        user_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        exclude_work_sessions: bool = False,
    ) -> List[ConversationSession]:
        """Get sessions for a specific project
        
        Args:
            project_id: Project UUID string
            user_id: Optional filter by user ID
            limit: Max number of sessions to return
            offset: Offset for pagination
            
        Returns:
            List of ConversationSession
        """
        session = await self._get_session()
        try:
            conditions = [
                ConversationSession.project_id == uuid.UUID(project_id),
                ConversationSession.deleted_at.is_(None)
            ]
            if exclude_work_sessions:
                conditions.append(ConversationSession.context["job_work_session"].as_string().is_(None))
                conditions.append(chat_surface_condition())
            else:
                conditions.append(exclude_work_chats())
            
            if user_id:
                conditions.append(ConversationSession.user_id == user_id)
            
            query = select(ConversationSession).where(and_(*conditions)).options(
                selectinload(ConversationSession.participants)
            )
            query = query.order_by(
                desc(ConversationSession.is_pinned),
                desc(
                    func.coalesce(
                        ConversationSession.last_activity,
                        ConversationSession.session_start,
                    )
                ).nullslast(),
                desc(ConversationSession.session_start).nullslast(),
                desc(ConversationSession.id),
            )
            query = query.limit(limit).offset(offset)
            
            result = await session.execute(query)
            rows = list(result.scalars().all())
            return rows
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def get_active_session(
        self,
        user_id: str,
        character_name: Optional[str] = None,
        *,
        exclude_private_root: bool = False,
    ) -> Optional[ConversationSession]:
        """Get the most recent active session for a user
        
        Args:
            user_id: User ID
            character_name: Optional filter by character
            
        Returns:
            ConversationSession or None
        """
        session = await self._get_session()
        try:
            if exclude_private_root and character_name:
                previous_id = await self._find_previous_active_non_root_session(
                    session,
                    user_id=user_id,
                    character_name=character_name,
                )
                if previous_id is None:
                    return None
                return await session.get(ConversationSession, previous_id)
            conditions = [
                ConversationSession.user_id == user_id,
                ConversationSession.is_active == True,
                ConversationSession.deleted_at.is_(None),
                exclude_work_chats(),
            ]
            if character_name:
                conditions.append(ConversationSession.character_name == character_name)
            
            query = select(ConversationSession).where(
                and_(*conditions)
            ).order_by(
                desc(
                    func.coalesce(
                        ConversationSession.last_activity,
                        ConversationSession.session_start,
                    )
                ).nullslast(),
                desc(ConversationSession.session_start).nullslast(),
                desc(ConversationSession.id),
            ).limit(1)
            
            result = await session.execute(query)
            row = result.scalar_one_or_none()
            return row
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def update_session(
        self,
        session_id: str,
        touch_activity: bool = True,
        expected_character_name: Optional[str] = None,
        expected_title: Optional[str] = None,
        actor_user_id: Optional[str] = None,
        **kwargs
    ) -> bool:
        """Update session fields
        
        Args:
            session_id: Session UUID string
            expected_character_name: Optional optimistic-concurrency guard. If
                set, the update is applied only while the row still contains
                this character name.
            expected_title: Optional optimistic-concurrency guard for generated
                title updates.
            **kwargs: Fields to update (title, is_active, etc.)
            
        Returns:
            True if updated successfully
        """
        session = await self._get_session()
        try:
            if touch_activity:
                kwargs['last_activity'] = datetime.utcnow()
            if kwargs.get("last_activity") is not None:
                kwargs["last_activity"] = _monotonic_activity(
                    kwargs["last_activity"]
                )
            
            conditions = [ConversationSession.id == uuid.UUID(session_id), exclude_work_chats()]
            if "deleted_at" not in kwargs:
                conditions.append(ConversationSession.deleted_at.is_(None))
            if expected_character_name is not None:
                conditions.append(
                    ConversationSession.character_name == expected_character_name
                )
            if expected_title is not None:
                conditions.append(ConversationSession.title == expected_title)

            stmt = update(ConversationSession).where(and_(*conditions)).values(**kwargs)
            
            result = await session.execute(stmt)
            await session.commit()
            return result.rowcount > 0
        except Exception as e:
            await session.rollback()
            raise e
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def mark_session_read_monotonic(
        self,
        session_id: str,
        read_at: datetime,
        *,
        user_id: Optional[str] = None,
    ) -> datetime | None:
        """Advance a viewer's session read fence without regressing a newer read.

        The caller captures ``read_at`` at request entry.  For the owner (or
        legacy callers omitting ``user_id``), ``conversation_sessions.last_read_at``
        is updated atomically.  For any other joined participant, only that
        participant's ``participant_metadata.last_read_at`` advances so other
        members keep their unread state.
        """

        normalized_read_at = parse_participant_timestamp(read_at) or read_at
        session_uuid = uuid.UUID(session_id)
        actor = str(user_id or "").strip() or None
        session = await self._get_session()
        try:
            owner_row = (
                await session.execute(
                    select(ConversationSession.id, ConversationSession.user_id).where(
                        ConversationSession.id == session_uuid,
                        ConversationSession.deleted_at.is_(None),
                    )
                )
            ).first()
            if owner_row is None:
                return None
            if actor is None or str(owner_row[1] or "") == actor:
                effective_read_at = case(
                    (ConversationSession.last_read_at.is_(None), normalized_read_at),
                    (ConversationSession.last_read_at < normalized_read_at, normalized_read_at),
                    else_=ConversationSession.last_read_at,
                )
                result = await session.execute(
                    update(ConversationSession)
                    .where(
                        ConversationSession.id == session_uuid,
                        ConversationSession.deleted_at.is_(None),
                    )
                    .values(last_read_at=effective_read_at)
                    .returning(ConversationSession.last_read_at)
                )
                durable_read_at = result.scalar_one_or_none()
                await session.commit()
                return durable_read_at

            participant = (
                await session.execute(
                    select(ConversationParticipant)
                    .where(
                        ConversationParticipant.session_id == session_uuid,
                        ConversationParticipant.participant_type == "user",
                        ConversationParticipant.participant_id == actor,
                        ConversationParticipant.status == "joined",
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if participant is None:
                # A non-participating global admin can still clear their own
                # inbox notifications without mutating the owner's read fence
                # or silently enrolling themselves as a participant.
                return normalized_read_at
            meta = dict(participant.participant_metadata or {}) if isinstance(
                participant.participant_metadata, dict
            ) else {}
            existing = parse_participant_timestamp(meta.get("last_read_at"))
            if existing is not None and existing >= normalized_read_at:
                await session.commit()
                return existing
            meta["last_read_at"] = format_participant_timestamp(normalized_read_at)
            participant.participant_metadata = meta
            participant.updated_at = normalized_read_at
            await session.commit()
            return normalized_read_at
        except Exception:
            await session.rollback()
            raise
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def set_session_pin(
        self,
        session_id: str,
        *,
        user_id: str,
        is_pinned: bool,
        changed_at: Optional[datetime] = None,
    ) -> tuple[bool, Optional[datetime], Optional[datetime]] | None:
        """Persist a per-user pin without moving ``last_activity``.

        Returns the resulting ``(is_pinned, pinned_at, pin_updated_at)`` tuple,
        or ``None`` when the session does not exist or the non-owner actor has
        no joined participant row to store a personal pin on.
        """

        session_uuid = uuid.UUID(session_id)
        actor = str(user_id or "").strip()
        if not actor:
            return None
        stamp = parse_participant_timestamp(changed_at) or datetime.utcnow()
        pinned_at = stamp if is_pinned else None
        session = await self._get_session()
        try:
            owner_row = (
                await session.execute(
                    select(ConversationSession.id, ConversationSession.user_id).where(
                        ConversationSession.id == session_uuid,
                        ConversationSession.deleted_at.is_(None),
                    )
                )
            ).first()
            if owner_row is None:
                return None
            if str(owner_row[1] or "") == actor:
                await session.execute(
                    update(ConversationSession)
                    .where(
                        ConversationSession.id == session_uuid,
                        ConversationSession.deleted_at.is_(None),
                    )
                    .values(
                        is_pinned=bool(is_pinned),
                        pinned_at=pinned_at,
                        pin_updated_at=stamp,
                    )
                )
                await session.commit()
                return (bool(is_pinned), pinned_at, stamp)

            participant = (
                await session.execute(
                    select(ConversationParticipant)
                    .where(
                        ConversationParticipant.session_id == session_uuid,
                        ConversationParticipant.participant_type == "user",
                        ConversationParticipant.participant_id == actor,
                        ConversationParticipant.status == "joined",
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if participant is None:
                return None
            meta = dict(participant.participant_metadata or {}) if isinstance(
                participant.participant_metadata, dict
            ) else {}
            meta["is_pinned"] = bool(is_pinned)
            meta["pinned_at"] = format_participant_timestamp(pinned_at)
            meta["pin_updated_at"] = format_participant_timestamp(stamp)
            participant.participant_metadata = meta
            participant.updated_at = stamp
            await session.commit()
            return (bool(is_pinned), pinned_at, stamp)
        except Exception:
            await session.rollback()
            raise
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def update_session_title(
        self,
        session_id: str,
        title: str,
        source: Optional[str] = None,
        expected_title: Optional[str] = None,
    ) -> bool:
        """Update session title
        
        Args:
            session_id: Session UUID string
            title: New title
            
        Returns:
            True if updated
        """
        session = await self._get_session()
        try:
            updated = await update_title_in_transaction(
                session,
                uuid.UUID(session_id),
                title,
                source=source,
                expected_title=expected_title,
            )
            await session.commit()
            return updated
        except Exception:
            await session.rollback()
            raise
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def deactivate_session(
        self,
        session_id: str,
        touch_activity: bool = True,
    ) -> bool:
        """Mark session as inactive
        
        Args:
            session_id: Session UUID string
            
        Returns:
            True if updated
        """
        return await self.update_session(
            session_id,
            is_active=False,
            touch_activity=touch_activity,
        )
    
    async def delete_session(
        self,
        session_id: str,
        *,
        actor_user_id: Optional[str] = None,
    ) -> bool:
        """Soft delete a session (mark as deleted, actual deletion after 3 months)
        
        Args:
            session_id: Session UUID string
            
        Returns:
            True if marked as deleted
        """
        # Soft deletion is lifecycle metadata; do not move a session's
        # activity marker immediately before it leaves the history list.
        deleted = await self.update_session(
            session_id,
            touch_activity=False,
            actor_user_id=actor_user_id,
            deleted_at=datetime.utcnow(),
        )
        if deleted:
            # The transcript is retained, but the private persona state is not.
            try:
                await current_persona().discard_conversation(session_id)
            except Exception as error:
                # The conversation is already deleted; report the cleanup failure without a retry loop.
                logger.warning("削除した会話の担当の状態を消去できませんでした (%s)", type(error).__name__)
        return deleted
    
    async def permanently_delete_old_sessions(self, days: int | None = None) -> int:
        """Permanently delete sessions past the shared deletion retention.
        
        Args:
            days: Number of days after soft deletion.  When omitted, the
                shared ``AOITALK_DELETION_RETENTION_DAYS`` policy is used.
            
        Returns:
            Number of sessions permanently deleted
        """
        from datetime import timedelta
        if days is None:
            from ..services.content_deletion_service import get_deletion_retention_days

            days = get_deletion_retention_days()
        if days <= 0:
            from ..services.content_deletion_service import DEFAULT_DELETION_RETENTION_DAYS

            days = DEFAULT_DELETION_RETENTION_DAYS
        
        session = await self._get_session()
        try:
            cutoff_date = datetime.utcnow() - timedelta(days=days)
            
            stmt = delete(ConversationSession).where(
                and_(
                    ConversationSession.deleted_at.isnot(None),
                    ConversationSession.deleted_at < cutoff_date
                )
            )
            result = await session.execute(stmt)
            await session.commit()
            return result.rowcount
        except Exception as e:
            await session.rollback()
            raise e
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    # ─── Participant CRUD ────────────────────────────────────────────────

    async def ensure_participant(
        self,
        session_id: str,
        participant_type: str,
        participant_id: str,
        *,
        display_name: str = "",
        role: str = "member",
        status: str = "joined",
        auto_respond: bool = False,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ConversationParticipant:
        """Create or update one conversation participant."""
        session = await self._get_session()
        try:
            uid = uuid.UUID(session_id)
            result = await session.execute(
                select(ConversationParticipant).where(
                    and_(
                        ConversationParticipant.session_id == uid,
                        ConversationParticipant.participant_type == participant_type,
                        ConversationParticipant.participant_id == participant_id,
                    )
                )
            )
            participant = result.scalar_one_or_none()
            if participant:
                participant.display_name = display_name or participant.display_name
                participant.role = role or participant.role
                participant.status = status or participant.status
                participant.auto_respond = auto_respond
                participant.participant_metadata = metadata or participant.participant_metadata or {}
            else:
                participant = ConversationParticipant(
                    session_id=uid,
                    participant_type=participant_type,
                    participant_id=participant_id,
                    display_name=display_name,
                    role=role,
                    status=status,
                    auto_respond=auto_respond,
                    participant_metadata=metadata or {},
                )
                session.add(participant)
            await session.commit()
            await session.refresh(participant)
            return participant
        except Exception as e:
            await session.rollback()
            raise e
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def get_session_participants(
        self, session_id: str
    ) -> List[ConversationParticipant]:
        session = await self._get_session()
        try:
            result = await session.execute(
                select(ConversationParticipant)
                .where(ConversationParticipant.session_id == uuid.UUID(session_id))
                .order_by(ConversationParticipant.created_at, ConversationParticipant.id)
            )
            return list(result.scalars().all())
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def user_has_session_access(self, session_id: str, user_id: str) -> bool:
        session = await self._get_session()
        try:
            result = await session.execute(
                select(ConversationSession.id, ConversationSession.project_id)
                .where(
                    and_(
                        ConversationSession.id == uuid.UUID(session_id),
                        ConversationSession.deleted_at.is_(None),
                        or_(
                            ConversationSession.user_id == user_id,
                            ConversationSession.id.in_(
                                select(ConversationParticipant.session_id).where(
                                    and_(
                                        ConversationParticipant.session_id
                                        == uuid.UUID(session_id),
                                        ConversationParticipant.participant_type
                                        == "user",
                                        ConversationParticipant.participant_id == user_id,
                                        ConversationParticipant.status == "joined",
                                    )
                                )
                            ),
                        ),
                    )
                )
                .limit(1)
            )
            row = result.first()
            if row is None:
                return False
            project_id = row[1]
            if project_id is None:
                return True
            try:
                user_uuid = uuid.UUID(str(user_id))
            except (TypeError, ValueError):
                return False
            from .project_repository import ProjectRepository

            return await ProjectRepository.has_permission(
                session, project_id, user_uuid, "read"
            )
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def user_has_session_write_access(self, session_id: str, user_id: str) -> bool:
        """Return whether a user may generate or mutate a conversation.

        Participation in a conversation is governed by the participant list
        plus project *read*: an invited participant (role ``member``) of a
        shared conversation may post human messages even when the project
        grants them no project *write*. Project write still guards project
        resources themselves (file transforms via slash commands and group
        management re-check it explicitly), and non-participants are denied
        by the participant lookup above.
        """
        session = await self._get_session()
        try:
            result = await session.execute(
                select(ConversationSession.id, ConversationSession.project_id)
                .where(
                    and_(
                        ConversationSession.id == uuid.UUID(session_id),
                        ConversationSession.deleted_at.is_(None),
                        or_(
                            ConversationSession.user_id == user_id,
                            ConversationSession.id.in_(
                                select(ConversationParticipant.session_id).where(
                                    and_(
                                        ConversationParticipant.session_id
                                        == uuid.UUID(session_id),
                                        ConversationParticipant.participant_type
                                        == "user",
                                        ConversationParticipant.participant_id == user_id,
                                        ConversationParticipant.status == "joined",
                                        ConversationParticipant.role.in_(
                                            ["owner", "admin", "member"]
                                        ),
                                    )
                                )
                            ),
                        ),
                    )
                )
                .limit(1)
            )
            row = result.first()
            if row is None:
                return False
            project_id = row[1]
            if project_id is None:
                return True
            try:
                user_uuid = uuid.UUID(str(user_id))
            except (TypeError, ValueError):
                return False
            from .project_repository import ProjectRepository

            # See the docstring: conversation participation needs project
            # read, not project write.
            return await ProjectRepository.has_permission(
                session, project_id, user_uuid, "read"
            )
        finally:
            if not self._session:
                await _close_owned_session(session)

    # ─── Message CRUD ───────────────────────────────────────────────────

    async def _ensure_linear_parent_links(
        self, session: AsyncSession, session_id: str
    ) -> None:
        result = await session.execute(
            select(ConversationMessage)
            .where(ConversationMessage.session_id == uuid.UUID(session_id))
            .order_by(ConversationMessage.created_at, ConversationMessage.id)
        )
        previous: Optional[ConversationMessage] = None
        root_roles: set[str] = set()
        changed = False
        for message in result.scalars().all():
            if message.is_active_branch is None:
                message.is_active_branch = True
                changed = True
            # Root siblings are grouped by role.  A non-zero branch index for
            # an already-seen root role is an explicit branch boundary; keep
            # it instead of attaching it to the preceding active path.  The
            # fallback rows from legacy flat transcripts use branch_index=0
            # (or a role not seen at the root) and still need repair.
            explicit_root_sibling = (
                message.parent_message_id is None
                and message.branch_index not in (None, 0)
                and message.role in root_roles
            )
            if (
                previous
                and message.parent_message_id is None
                and not explicit_root_sibling
            ):
                message.parent_message_id = previous.id
                if message.branch_index is None:
                    message.branch_index = 0
                changed = True
            if message.parent_message_id is None:
                root_roles.add(message.role)
            if message.is_active_branch:
                previous = message
        if changed:
            await session.flush()

    async def _latest_active_message(
        self, session: AsyncSession, session_id: str
    ) -> Optional[ConversationMessage]:
        result = await session.execute(
            select(ConversationMessage)
            .where(
                and_(
                    ConversationMessage.session_id == uuid.UUID(session_id),
                    ConversationMessage.is_active_branch == True,
                )
            )
            .order_by(desc(ConversationMessage.created_at), desc(ConversationMessage.id))
            .limit(1)
        )
        return result.scalar_one_or_none()
    
    async def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
        token_count: Optional[int] = None,
        sender_type: Optional[str] = None,
        sender_id: Optional[str] = None,
        sender_display_name: Optional[str] = None,
        actor_user_id: Optional[str] = None,
        actor_role: Optional[str] = None,
        branch_from_message_id: Optional[str] = None,
        message_id: Optional[str] = None,
        explicit_parent_message_id: Optional[str] = None,
        is_active_branch: bool = True,
        authorize_in_transaction: Optional[
            Callable[[AsyncSession], Awaitable[bool]]
        ] = None,
    ) -> ConversationMessage:
        """Add a message to a session
        
        Args:
            session_id: Session UUID string
            role: Message role ('user' or 'assistant')
            content: Message content
            metadata: Optional message metadata
            token_count: Optional token count
            authorize_in_transaction: Optional server-side check that runs in
                the same database transaction as the INSERT, before the
                Project / ConversationSession row locks (so callers that lock
                Job / Step rows keep the Step -> Job -> Session order).  The
                rows it locks stay locked until the insert commits.  A False
                verdict never removes an already persisted message with the
                same ``client_message_id`` (a replay still returns it); a new
                insert is refused with ``ConversationMessageAuthorizationRejected``.
            
        Returns:
            Created ConversationMessage
        """
        session = await self._get_session()
        try:
            session_uuid = uuid.UUID(session_id)
            authorized = True
            if authorize_in_transaction is not None:
                authorized = bool(await authorize_in_transaction(session))
            report_authorize = _aoidots_report_authorizer.get() if role == "assistant" else None
            if authorized and report_authorize is not None:
                authorized = bool(await report_authorize(session))
            # Project-bound automatic memory validation locks Project before
            # ConversationSession.  Discover the binding without a lock, then
            # acquire the parent row before the durable session lock so a live
            # chat write cannot form Session -> Project while the memory path
            # holds Project -> Session.  The authoritative session row is
            # re-read immediately afterwards; a concurrent Project deletion
            # can therefore safely leave the surviving session unbound.
            bound_project_id = await session.scalar(
                select(ConversationSession.project_id).where(
                    and_(
                        ConversationSession.id == session_uuid,
                        ConversationSession.deleted_at.is_(None),
                    )
                )
            )
            if bound_project_id is not None:
                await session.execute(
                    select(Project.id)
                    .where(Project.id == bound_project_id)
                    .with_for_update()
                )

            # Serialize all writers that participate in the durable
            # client-message idempotency contract.  The BFF takes the same
            # row lock, so a retry cannot race the counter update.
            session_row = await session.scalar(
                select(ConversationSession)
                .where(
                    and_(
                        ConversationSession.id == session_uuid,
                        ConversationSession.deleted_at.is_(None),
                    )
                )
                .with_for_update()
            )
            if session_row is None:
                raise ValueError("Session not found or deleted")

            if actor_user_id is not None:
                await self._assert_locked_message_write_access(
                    session,
                    session_row,
                    actor_user_id=str(actor_user_id),
                    actor_role=actor_role,
                )

            message_metadata = dict(metadata or {})
            raw_client_message_id = message_metadata.get("client_message_id")
            client_message_id = (
                str(raw_client_message_id).strip()
                if raw_client_message_id not in (None, "")
                else None
            )
            if client_message_id and len(client_message_id) > 512:
                raise ValueError("client_message_id exceeds 512 characters")

            if client_message_id:
                existing = await session.scalar(
                    select(ConversationMessage)
                    .where(
                        and_(
                            ConversationMessage.session_id == session_uuid,
                            ConversationMessage.client_message_id
                            == client_message_id,
                        )
                    )
                    .limit(1)
                )
                if existing is not None:
                    if (
                        existing.role != role
                        or existing.content != content
                        or existing.sender_id != sender_id
                    ):
                        raise ConversationMessageIdempotencyConflict(
                            "client_message_id idempotency conflict"
                        )
                    setattr(existing, "_idempotency_replayed", True)
                    return existing

            if not authorized:
                raise ConversationMessageAuthorizationRejected(
                    "message insert rejected by in-transaction authorization"
                )

            await self._ensure_linear_parent_links(session, session_id)

            parent_message_id: Optional[uuid.UUID] = None
            branch_index = 0
            if branch_from_message_id and role == "user":
                original_id = uuid.UUID(str(branch_from_message_id))
                original = await session.scalar(
                    select(ConversationMessage).where(
                        ConversationMessage.id == original_id,
                        ConversationMessage.session_id == session_uuid,
                    ).with_for_update().execution_options(populate_existing=True)
                )
                if original is None:
                    raise ValueError(f"Message not found: {branch_from_message_id}")
                message_metadata = original.edited_metadata(message_metadata)
                parent_message_id = original.parent_message_id
                await self._deactivate_branch_from_message(
                    session, str(original.id), session_id
                )
                branch_index = await self._count_branch_siblings(
                    session,
                    session_id,
                    str(parent_message_id) if parent_message_id else None,
                )
            elif explicit_parent_message_id:
                explicit_parent = await session.scalar(
                    select(ConversationMessage).where(
                        ConversationMessage.id
                        == uuid.UUID(str(explicit_parent_message_id)),
                        ConversationMessage.session_id == session_uuid,
                    )
                )
                if explicit_parent is None:
                    raise ValueError(
                        f"Message not found: {explicit_parent_message_id}"
                    )
                parent_message_id = explicit_parent.id
                branch_index = await self._count_branch_siblings(
                    session, session_id, str(parent_message_id)
                )
            else:
                parent = await self._latest_active_message(session, session_id)
                parent_message_id = parent.id if parent else None
                branch_index = await self._count_branch_siblings(
                    session, session_id, str(parent_message_id) if parent_message_id else None
                )

            message_identity = (
                {"id": uuid.UUID(str(message_id))} if message_id else {}
            )

            message = ConversationMessage(
                **message_identity,
                session_id=session_uuid,
                role=role,
                content=content,
                parent_message_id=parent_message_id,
                branch_index=branch_index,
                is_active_branch=is_active_branch,
                message_metadata=message_metadata,
                client_message_id=client_message_id,
                sender_type=sender_type,
                sender_id=sender_id,
                sender_display_name=sender_display_name,
                token_count=token_count
            )
            session.add(message)
            if Features.autonomous_agent_runtime():
                await record_chat_message_event(session, message, session_row)
            
            # Persist chat activity only for user/assistant turns. System or
            # maintenance rows must not move the sidebar history.
            update_values = {
                # Legacy sessions may have a NULL counter.  Coalesce at the
                # database boundary so the first successful write establishes
                # the correct numeric count instead of preserving NULL.
                "message_count": func.coalesce(ConversationSession.message_count, 0) + 1,
            }
            if role in {"user", "assistant"}:
                update_values["last_activity"] = _monotonic_activity(
                    datetime.utcnow()
                )
                update_values["development_status"] = (
                    "working" if role == "user" else "waiting_for_user"
                )
            stmt = update(ConversationSession).where(
                and_(
                    ConversationSession.id == uuid.UUID(session_id),
                    ConversationSession.deleted_at.is_(None),
                )
            ).values(**update_values)
            await session.execute(stmt)
            
            await session.commit()
            await session.refresh(message)
            self._queue_message_attachments(message, session_row.user_id)
            return message
        except Exception as e:
            await session.rollback()
            raise e
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def set_message_reaction(
        self, session_id: uuid.UUID, message_id: uuid.UUID, reader: str, name: str, emoji: str, on: bool,
    ) -> tuple[list[dict], bool] | None:
        """Serialize changes to one post without touching conversation activity or read state."""
        session = await self._get_session()
        try:
            if not await ConversationRepository(session).user_has_session_access(str(session_id), reader):
                return None
            message = await session.scalar(
                select(ConversationMessage)
                .where(
                    ConversationMessage.session_id == session_id,
                    ConversationMessage.id == message_id,
                    ConversationMessage.deleted_at.is_(None),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if message is None:
                return None
            metadata = message.message_metadata or {}
            reactions = copy.deepcopy(metadata.get("reactions", []))
            group = next((item for item in reactions if item["emoji"] == emoji), None)
            users = group["users"] if group else []
            present = any(user["id"] == reader for user in users)
            if present == on:
                return reactions, False
            if on:
                if group is None:
                    reactions.append({"emoji": emoji, "users": users})
                users.append({"id": reader, "name": name})
            else:
                users[:] = [user for user in users if user["id"] != reader]
                if not users:
                    reactions.remove(group)
            message.message_metadata = {**metadata, "reactions": reactions}
            message.updated_at = datetime.utcnow()
            await session.commit()
            return reactions, True
        except Exception:
            await session.rollback()
            raise
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def update_message_metadata(
        self,
        session_id: Union[str, uuid.UUID],
        message_id: Union[str, uuid.UUID],
        updates: Optional[Dict[str, Any]],
    ) -> bool:
        """Merge metadata into one live message in its canonical session.

        The session and message rows are locked in that order so concurrent
        receipt writers serialize their read/merge/write cycle.  Only the
        ``message_metadata`` JSON document is changed; sender fields and other
        identity-bearing columns remain server-owned.
        """

        try:
            session_uuid = uuid.UUID(str(session_id))
            message_uuid = uuid.UUID(str(message_id))
        except (TypeError, ValueError, AttributeError):
            return False

        if updates is None:
            normalized_updates: Dict[str, Any] = {}
        elif isinstance(updates, dict):
            normalized_updates = copy.deepcopy(updates)
            normalized_updates.pop("reactions", None)
        else:
            return False

        session = await self._get_session()
        try:
            # Do not let a pending caller-side ORM mutation flush before the
            # authorization/session lock is acquired.
            with session.no_autoflush:
                conversation = await session.scalar(
                    select(ConversationSession)
                    .where(
                        ConversationSession.id == session_uuid,
                        ConversationSession.deleted_at.is_(None),
                    )
                    .with_for_update()
                )
                if conversation is None:
                    return False

                message = await session.scalar(
                    select(ConversationMessage)
                    .where(
                        ConversationMessage.id == message_uuid,
                        ConversationMessage.session_id == session_uuid,
                        ConversationMessage.deleted_at.is_(None),
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if message is None:
                    return False

                existing_metadata = message.message_metadata
                if existing_metadata is None:
                    merged_metadata: Dict[str, Any] = {}
                elif isinstance(existing_metadata, dict):
                    merged_metadata = copy.deepcopy(existing_metadata)
                else:
                    # Avoid replacing a malformed/encrypted JSON payload with
                    # a partial client document.
                    return False

                merged_metadata.update(normalized_updates)
                if merged_metadata != existing_metadata:
                    message.message_metadata = merged_metadata
                    await session.flush()

            await session.commit()
            return True
        except Exception:
            await session.rollback()
            raise
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def get_session_messages(
        self,
        session_id: str,
        limit: Optional[int] = None,
        offset: int = 0,
        since: Optional[datetime] = None,
        include_sync_fingerprint: bool = False,
    ) -> List[ConversationMessage]:
        """Get messages for a session

        Args:
            session_id: Session UUID string
            limit: Max messages to return (None for all)
            offset: Offset for pagination
            since: 指定時は updated_at（無ければ created_at）がこの時刻より
                後のメッセージだけを返す差分取得。低帯域環境の再取得量削減用。

        Returns:
            List of ConversationMessage ordered by created_at
        """
        session = await self._get_session()
        try:
            return await self._get_session_messages_in_session(
                session,
                session_id,
                limit=limit,
                offset=offset,
                since=since,
                include_sync_fingerprint=include_sync_fingerprint,
            )
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def _get_session_messages_in_session(
        self,
        session: AsyncSession,
        session_id: str,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
        since: Optional[datetime] = None,
        include_sync_fingerprint: bool = False,
    ) -> List[ConversationMessage]:
        await self._ensure_linear_parent_links(session, session_id)
        query = (
            select(
                ConversationMessage,
                conversation_message_sync_fingerprint_expression().label(
                    "_sync_fingerprint"
                ),
            )
            if include_sync_fingerprint
            else select(ConversationMessage)
        ).where(
            ConversationMessage.session_id == uuid.UUID(session_id)
        ).order_by(ConversationMessage.created_at)

        if since is not None:
            # commit 待ちの行が cursor より古い timestamp を持つ競合でも
            # 取りこぼさないよう 5 秒だけ重ねて取得する。branch切替で
            # inactive化された行もtombstoneとして返し、クライアント側で除去する。
            from datetime import timedelta
            from sqlalchemy import func

            since_floor = since - timedelta(seconds=5)

            query = query.where(
                func.coalesce(
                    ConversationMessage.updated_at,
                    ConversationMessage.created_at,
                )
                > since_floor
            )
        else:
            # 初回全量は現在のactive branchだけを返す。
            query = query.where(
                or_(
                    ConversationMessage.is_active_branch == True,
                    ConversationMessage.is_active_branch.is_(None),
                )
            )

        if offset:
            query = query.offset(offset)
        if limit:
            query = query.limit(limit)

        result = await session.execute(query)
        if include_sync_fingerprint:
            messages: list[ConversationMessage] = []
            for item in result.unique().all():
                message = item[0]
                setattr(message, "_sync_fingerprint", item[1])
                messages.append(message)
            return messages
        return list(result.scalars().all())

    async def get_session_messages_with_branch_info(
        self,
        session_id: str,
        limit: Optional[int] = None,
        offset: int = 0,
        since: Optional[datetime] = None,
        include_sync_fingerprint: bool = False,
    ) -> tuple[List[ConversationMessage], Dict[str, Dict[str, int]]]:
        """Get full/delta messages and their branch projection in one session."""
        session = await self._get_session()
        try:
            messages = await self._get_session_messages_in_session(
                session,
                session_id,
                limit=limit,
                offset=offset,
                since=since,
                include_sync_fingerprint=include_sync_fingerprint,
            )
            branch_info = await self._get_branch_info_for_messages_in_session(
                session, session_id, messages
            )
            return messages, branch_info
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def get_recent_messages(
        self,
        session_id: str,
        count: int = 20
    ) -> List[ConversationMessage]:
        """Get the most recent messages for a session
        
        Args:
            session_id: Session UUID string
            count: Number of recent messages
            
        Returns:
            List of ConversationMessage (oldest first)
        """
        session = await self._get_session()
        try:
            # Subquery to get latest N message IDs
            subq = select(ConversationMessage.id).where(
                ConversationMessage.session_id == uuid.UUID(session_id)
            ).order_by(desc(ConversationMessage.created_at)).limit(count)
            
            # Main query to get those messages in chronological order
            query = select(ConversationMessage).where(
                ConversationMessage.id.in_(subq)
            ).order_by(ConversationMessage.created_at)
            
            result = await session.execute(query)
            return list(result.scalars().all())
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def get_active_messages_for_turn(
        self, session_id: str, *, count: int = 1,
        message_id: str | None = None, agent_run_id: str | None = None,
        created_at: datetime | None = None, role: str | None = None,
    ) -> List[ConversationMessage]:
        """Read a bounded active turn, with branch/session predicates before LIMIT.

        Exact selectors query the row directly rather than a recent-message
        window. This inspector read never repairs branches or writes links.
        """
        try:
            session_uuid = uuid.UUID(session_id)
            message_uuid = uuid.UUID(message_id) if message_id else None
        except (ValueError, TypeError):
            return []
        session = await self._get_session()
        try:
            query = select(ConversationMessage).where(
                ConversationMessage.session_id == session_uuid,
                ConversationMessage.deleted_at.is_(None),
                or_(ConversationMessage.is_active_branch.is_(True), ConversationMessage.is_active_branch.is_(None)),
            )
            if message_uuid:
                query = query.where(ConversationMessage.id == message_uuid)
            if agent_run_id:
                query = query.where(ConversationMessage.message_metadata["agent_run_id"].as_string() == agent_run_id)
            if created_at is not None:
                query = query.where(ConversationMessage.created_at == created_at)
            if role in {"user", "assistant"}:
                query = query.where(ConversationMessage.role == role)
            query = query.order_by(ConversationMessage.created_at.desc(), ConversationMessage.id.desc()).limit(max(1, min(count, 100)))
            result = await session.execute(query)
            return list(reversed(result.scalars().all()))
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def count_user_sessions(self, user_id: str) -> int:
        """Count total sessions for a user
        
        Args:
            user_id: User ID
            
        Returns:
            Session count
        """
        session = await self._get_session()
        try:
            from sqlalchemy import func
            query = select(func.count()).where(
                ConversationSession.user_id == user_id, exclude_work_chats()
            )
            result = await session.execute(query)
            return result.scalar() or 0
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    # ─── Branching Operations ─────────────────────────────────────────────

    @staticmethod
    def _queue_message_attachments(message, actor):
        from ..services.media_index_worker import notify_media_source
        for index, _ in enumerate((message.message_metadata or {}).get("attachments") or []):
            notify_media_source(actor, "chat_attachment", f"{message.id}:{index}")
    
    async def add_message_with_parent(
        self,
        session_id: str,
        role: str,
        content: str,
        parent_message_id: Optional[str] = None,
        branch_index: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
        token_count: Optional[int] = None
    ) -> ConversationMessage:
        """Add a message with parent linkage for branching support
        
        Args:
            session_id: Session UUID string
            role: Message role ('user' or 'assistant')
            content: Message content
            parent_message_id: Optional parent message ID
            branch_index: Branch index among siblings
            metadata: Optional message metadata
            token_count: Optional token count
            
        Returns:
            Created ConversationMessage
        """
        session = await self._get_session()
        try:
            result = await session.execute(
                select(ConversationSession).where(
                    and_(
                        ConversationSession.id == uuid.UUID(session_id),
                        ConversationSession.deleted_at.is_(None),
                    )
                )
            )
            session_row = result.scalar_one_or_none()
            if session_row is None:
                raise ValueError("Session not found or deleted")

            message = ConversationMessage(
                session_id=uuid.UUID(session_id),
                role=role,
                content=content,
                parent_message_id=uuid.UUID(parent_message_id) if parent_message_id else None,
                branch_index=branch_index,
                is_active_branch=True,
                message_metadata=metadata or {},
                token_count=token_count
            )
            session.add(message)
            if Features.autonomous_agent_runtime():
                await record_chat_message_event(session, message, session_row)
            
            # Persist chat activity only for user/assistant turns. System or
            # maintenance rows must not move the sidebar history.
            update_values = {
                "message_count": func.coalesce(ConversationSession.message_count, 0) + 1,
            }
            if role in {"user", "assistant"}:
                update_values["last_activity"] = _monotonic_activity(
                    datetime.utcnow()
                )
                update_values["development_status"] = (
                    "working" if role == "user" else "waiting_for_user"
                )
            stmt = update(ConversationSession).where(
                and_(
                    ConversationSession.id == uuid.UUID(session_id),
                    ConversationSession.deleted_at.is_(None),
                )
            ).values(**update_values)
            await session.execute(stmt)
            
            await session.commit()
            await session.refresh(message)
            self._queue_message_attachments(message, session_row.user_id)
            return message
        except Exception as e:
            await session.rollback()
            raise e
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def edit_message_and_branch(
        self,
        message_id: str,
        new_content: str
    ) -> ConversationMessage:
        """Edit a message by creating a new branch
        
        This deactivates the original message's branch and creates a new branch
        with the edited content. Following messages in the original branch are
        also deactivated.
        
        Args:
            message_id: ID of the message to edit
            new_content: New message content
            
        Returns:
            New ConversationMessage with edited content
        """
        session = await self._get_session()
        try:
            # Repair old flat history before branching so descendants can be
            # deactivated and branch siblings can be found consistently.
            message_result = await session.execute(
                select(ConversationMessage.session_id).where(
                    ConversationMessage.id == uuid.UUID(message_id)
                )
            )
            session_uuid = message_result.scalar_one_or_none()
            if session_uuid:
                await self._ensure_linear_parent_links(session, str(session_uuid))

            # Get the original message
            query = select(ConversationMessage).where(
                ConversationMessage.id == uuid.UUID(message_id)
            ).with_for_update().execution_options(populate_existing=True)
            result = await session.execute(query)
            original_msg = result.scalar_one_or_none()
            
            if not original_msg:
                raise ValueError(f"Message not found: {message_id}")
            
            # Deactivate the original message and all following messages in the same branch
            await self._deactivate_branch_from_message(session, message_id)
            
            # Count existing siblings to get new branch_index
            sibling_count = await self._count_branch_siblings(
                session, 
                str(original_msg.session_id),
                str(original_msg.parent_message_id) if original_msg.parent_message_id else None
            )
            
            # Create new message with same parent but new branch_index
            metadata = copy.deepcopy(original_msg.message_metadata or {})
            metadata.pop("agent_run_id", None)
            metadata.pop("context_snapshot", None)
            metadata.pop("context_manifest", None)
            metadata.pop("memory_selection_observation", None)
            # An edited reply carries no generationStats.
            metadata.pop("generation_stats", None)
            new_message = ConversationMessage(
                session_id=original_msg.session_id,
                role=original_msg.role,
                content=new_content,
                parent_message_id=original_msg.parent_message_id,
                sender_type=original_msg.sender_type,
                sender_id=original_msg.sender_id,
                sender_display_name=original_msg.sender_display_name,
                branch_index=sibling_count,  # New branch
                is_active_branch=True,
                message_metadata=metadata,
                token_count=None  # Will be recalculated
            )
            session.add(new_message)
            if Features.autonomous_agent_runtime():
                conversation = await session.get(ConversationSession, original_msg.session_id)
                await record_chat_message_event(session, new_message, conversation)
            await session.execute(
                update(ConversationSession)
                .where(ConversationSession.id == original_msg.session_id)
                .values(
                    message_count=func.coalesce(ConversationSession.message_count, 0) + 1,
                    last_activity=_monotonic_activity(datetime.utcnow()),
                )
            )
            await session.commit()
            await session.refresh(new_message)
            if (new_message.message_metadata or {}).get("attachments"):
                conversation = await session.get(ConversationSession, new_message.session_id)
                if conversation:
                    self._queue_message_attachments(new_message, conversation.user_id)
            return new_message
        except Exception as e:
            await session.rollback()
            raise e
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def _deactivate_branch_from_message(
        self,
        session: AsyncSession,
        message_id: str,
        session_id: Optional[str] = None,
    ):
        """Deactivate a message and every descendant in its session.

        Branch rows are retained, but a branch switch must not leave a stale
        active descendant below an inactive sibling.  Walk every child (not
        only currently-active children) so a previously inconsistent tree is
        repaired as well.  ``session_id`` is optional for existing callers;
        when omitted it is resolved from the root row before any update.
        """
        message_uuid = uuid.UUID(str(message_id))
        if session_id is None:
            session_result = await session.execute(
                select(ConversationMessage.session_id).where(
                    ConversationMessage.id == message_uuid
                )
            )
            session_uuid = session_result.scalar_one_or_none()
            if session_uuid is None:
                return
        else:
            session_uuid = uuid.UUID(str(session_id))

        # Mark the message as inactive, constrained to its conversation.
        stmt = update(ConversationMessage).where(
            and_(
                ConversationMessage.id == message_uuid,
                ConversationMessage.session_id == session_uuid,
            )
        ).values(is_active_branch=False)
        await session.execute(stmt)
        
        # Find and deactivate all child messages recursively.  Include
        # already-inactive children: their descendants may still be stale
        # active rows after a previously interrupted/legacy switch.
        query = select(ConversationMessage).where(
            and_(
                ConversationMessage.session_id == session_uuid,
                ConversationMessage.parent_message_id == message_uuid,
            )
        )
        result = await session.execute(query)
        children = list(result.scalars().all())
        
        for child in children:
            await self._deactivate_branch_from_message(
                session,
                str(child.id),
                str(session_uuid),
            )
    
    async def _count_branch_siblings(
        self,
        session: AsyncSession,
        session_id: str,
        parent_message_id: Optional[str]
    ) -> int:
        """Count number of sibling branches (messages with same parent)"""
        from sqlalchemy import func
        
        conditions = [ConversationMessage.session_id == uuid.UUID(session_id)]
        
        if parent_message_id:
            conditions.append(
                ConversationMessage.parent_message_id == uuid.UUID(parent_message_id)
            )
        else:
            conditions.append(ConversationMessage.parent_message_id.is_(None))
        
        query = select(func.count()).where(and_(*conditions))
        result = await session.execute(query)
        return result.scalar() or 0
    
    async def get_branch_siblings(
        self,
        message_id: str,
        session_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get all sibling branches for a message (including itself)
        
        Args:
            message_id: Message ID
            
        Returns:
            List of sibling message dicts with branch info
        """
        session = await self._get_session()
        try:
            # Get the message to find its parent
            message_conditions = [ConversationMessage.id == uuid.UUID(message_id)]
            if session_id is not None:
                message_conditions.append(
                    ConversationMessage.session_id == uuid.UUID(session_id)
                )
            query = select(ConversationMessage).where(and_(*message_conditions))
            result = await session.execute(query)
            message = result.scalar_one_or_none()
            
            if not message:
                return []

            session_id = str(message.session_id)

            await self._ensure_linear_parent_links(session, str(message.session_id))
            await session.refresh(message)
            
            # Find all siblings (same parent_message_id)
            if message.parent_message_id:
                sibling_query = select(ConversationMessage).where(
                    and_(
                        ConversationMessage.session_id == uuid.UUID(session_id),
                        ConversationMessage.parent_message_id == message.parent_message_id,
                    )
                ).order_by(ConversationMessage.branch_index)
            else:
                # Root messages - find all with null parent in this session
                sibling_query = select(ConversationMessage).where(
                    and_(
                        ConversationMessage.session_id == message.session_id,
                        ConversationMessage.parent_message_id.is_(None),
                        ConversationMessage.role == message.role
                    )
                ).order_by(ConversationMessage.branch_index)
            
            result = await session.execute(sibling_query)
            siblings = list(result.scalars().all())
            
            return [s.to_dict() for s in siblings]
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def switch_active_branch(
        self,
        session_id: str,
        target_message_id: str,
        expected_active_leaf_id: Optional[str] = None,
    ) -> bool:
        """Switch to a different branch by activating a message and its descendants
        
        Args:
            session_id: Session UUID string
            target_message_id: Message ID to switch to
            expected_active_leaf_id: Optional conditional switch.  When given,
                the session row is locked exactly as ``add_message`` locks it
                and the switch happens only if the current active leaf (the
                row ``add_message`` would parent on) is this message; the
                check and the switch are one transaction.  ``None`` keeps the
                unconditional behaviour.
            
        Returns:
            True if switched successfully; False (nothing changed) when the
            target is missing or the expected active leaf no longer matches
        """
        session = await self._get_session()
        try:
            if expected_active_leaf_id is not None:
                locked_session = await session.scalar(
                    select(ConversationSession)
                    .where(
                        and_(
                            ConversationSession.id == uuid.UUID(session_id),
                            ConversationSession.deleted_at.is_(None),
                        )
                    )
                    .with_for_update()
                )
                if locked_session is None:
                    await session.rollback()
                    return False
            await self._ensure_linear_parent_links(session, session_id)
            if expected_active_leaf_id is not None:
                active_leaf = await self._latest_active_message(session, session_id)
                if active_leaf is None or str(active_leaf.id) != str(expected_active_leaf_id):
                    await session.rollback()
                    return False
            session_uuid = uuid.UUID(session_id)
            # Get the target message
            query = select(ConversationMessage).where(
                and_(
                    ConversationMessage.id == uuid.UUID(target_message_id),
                    ConversationMessage.session_id == session_uuid,
                )
            )
            result = await session.execute(query)
            target_msg = result.scalar_one_or_none()
            
            if not target_msg:
                return False
            
            # Load all sibling roots in this session.  Each sibling owns a
            # complete subtree, so deactivating only the sibling rows would
            # leave old descendants active and mix two paths in the result.
            if target_msg.parent_message_id:
                sibling_query = select(ConversationMessage).where(
                    and_(
                        ConversationMessage.session_id == session_uuid,
                        ConversationMessage.parent_message_id == target_msg.parent_message_id,
                    )
                ).order_by(ConversationMessage.branch_index, ConversationMessage.id)
            else:
                # Root level - sibling grouping is by role, as in the branch
                # projection and get_branch_siblings APIs.
                sibling_query = select(ConversationMessage).where(
                    and_(
                        ConversationMessage.session_id == session_uuid,
                        ConversationMessage.parent_message_id.is_(None),
                        ConversationMessage.role == target_msg.role
                    )
                ).order_by(ConversationMessage.branch_index, ConversationMessage.id)
            
            sibling_result = await session.execute(sibling_query)
            siblings = list(sibling_result.scalars().all())
            for sibling in siblings:
                await self._deactivate_branch_from_message(
                    session,
                    str(sibling.id),
                    session_id,
                )
            
            # Activate the target message
            activate_stmt = update(ConversationMessage).where(
                and_(
                    ConversationMessage.id == uuid.UUID(target_message_id),
                    ConversationMessage.session_id == session_uuid,
                )
            ).values(is_active_branch=True)
            await session.execute(activate_stmt)
            
            # Activate descendants in the target branch
            await self._activate_branch_descendants(
                session, target_message_id, session_id
            )
            
            await session.commit()
            return True
        except Exception as e:
            await session.rollback()
            raise e
        finally:
            if not self._session:
                await _close_owned_session(session)
    
    async def _activate_branch_descendants(
        self,
        session: AsyncSession,
        message_id: str,
        session_id: str,
    ):
        """Recursively activate the first child branch of a message"""
        # Find children of this message
        query = select(ConversationMessage).where(
            and_(
                ConversationMessage.session_id == uuid.UUID(session_id),
                ConversationMessage.parent_message_id == uuid.UUID(message_id),
            )
        ).order_by(ConversationMessage.branch_index)
        
        result = await session.execute(query)
        children = list(result.scalars().all())
        
        if not children:
            return
        
        # Activate the first child (or the one with lowest branch_index)
        first_child = children[0]
        stmt = update(ConversationMessage).where(
            and_(
                ConversationMessage.id == first_child.id,
                ConversationMessage.session_id == uuid.UUID(session_id),
            )
        ).values(is_active_branch=True)
        await session.execute(stmt)
        
        # Recursively activate its descendants
        await self._activate_branch_descendants(
            session, str(first_child.id), session_id
        )
    
    async def get_active_branch_messages(
        self,
        session_id: str
    ) -> List[ConversationMessage]:
        """Get only messages in the active branch
        
        Args:
            session_id: Session UUID string
            
        Returns:
            List of ConversationMessage in active branch, ordered by created_at
        """
        session = await self._get_session()
        try:
            return await self._get_active_branch_messages_in_session(
                session, session_id
            )
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def _get_active_branch_messages_in_session(
        self,
        session: AsyncSession,
        session_id: str,
    ) -> List[ConversationMessage]:
        await self._ensure_linear_parent_links(session, session_id)
        query = select(ConversationMessage).where(
            and_(
                ConversationMessage.session_id == uuid.UUID(session_id),
                ConversationMessage.is_active_branch == True,
            )
        ).order_by(ConversationMessage.created_at)

        result = await session.execute(query)
        return list(result.scalars().all())

    async def get_active_branch_messages_with_branch_info(
        self,
        session_id: str,
    ) -> tuple[List[ConversationMessage], Dict[str, Dict[str, int]]]:
        """Get active messages and their branch projection in one session."""
        session = await self._get_session()
        try:
            messages = await self._get_active_branch_messages_in_session(
                session, session_id
            )
            branch_info = await self._get_branch_info_for_messages_in_session(
                session, session_id, messages
            )
            return messages, branch_info
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def _get_branch_info_for_messages_in_session(
        self,
        session: AsyncSession,
        session_id: str,
        messages: List[ConversationMessage],
    ) -> Dict[str, Dict[str, int]]:
        """Get sibling count and position for messages with one query.

        The caller repairs legacy linear parent links in this same session before
        invoking this helper. Messages with a parent share branches by parent;
        root messages keep the historical role-based grouping used by
        ``get_branch_siblings``.
        """
        if not messages:
            return {}

        parent_ids = {
            message.parent_message_id
            for message in messages
            if message.parent_message_id is not None
        }
        root_roles = {
            message.role
            for message in messages
            if message.parent_message_id is None
        }
        sibling_conditions = []
        if parent_ids:
            sibling_conditions.append(
                ConversationMessage.parent_message_id.in_(parent_ids)
            )
        if root_roles:
            sibling_conditions.append(
                and_(
                    ConversationMessage.parent_message_id.is_(None),
                    ConversationMessage.role.in_(root_roles),
                )
            )
        if not sibling_conditions:
            return {}

        result = await session.execute(
            select(
                ConversationMessage.id,
                ConversationMessage.parent_message_id,
                ConversationMessage.role,
            )
            .where(
                and_(
                    ConversationMessage.session_id == uuid.UUID(session_id),
                    or_(*sibling_conditions),
                )
            )
            .order_by(ConversationMessage.branch_index)
        )

        sibling_groups: Dict[tuple[str, str], List[uuid.UUID]] = {}
        for sibling_id, parent_message_id, role in result.all():
            key = (
                ("parent", str(parent_message_id))
                if parent_message_id is not None
                else ("root", role)
            )
            sibling_groups.setdefault(key, []).append(sibling_id)

        branch_info: Dict[str, Dict[str, int]] = {}
        for message in messages:
            key = (
                ("parent", str(message.parent_message_id))
                if message.parent_message_id is not None
                else ("root", message.role)
            )
            siblings = sibling_groups.get(key, [])
            branch_info[str(message.id)] = {
                "branch_count": len(siblings) or 1,
                "branch_index": next(
                    (
                        index
                        for index, sibling_id in enumerate(siblings)
                        if sibling_id == message.id
                    ),
                    0,
                ),
            }
        return branch_info

    async def get_message_by_id(
        self,
        message_id: str
    ) -> Optional[ConversationMessage]:
        """Get a single message by ID
        
        Args:
            message_id: Message UUID string
            
        Returns:
            ConversationMessage or None
        """
        session = await self._get_session()
        try:
            query = select(ConversationMessage).where(
                ConversationMessage.id == uuid.UUID(message_id)
            )
            result = await session.execute(query)
            return result.scalar_one_or_none()
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def delete_message(self, session_id: str, message_id: str) -> bool:
        """Tombstone exactly one message and the tool rows attached to it.

        Removes only the selected message. The tree
        links stay, so the following turns remain on the same path. Clients
        and sync hide a row with ``deleted_at``.
        """
        session = await self._get_session()
        try:
            session_uuid, message_uuid = uuid.UUID(session_id), uuid.UUID(message_id)
            row = (await session.execute(
                select(ConversationMessage).where(
                    ConversationMessage.id == message_uuid,
                    ConversationMessage.session_id == session_uuid,
                    ConversationMessage.deleted_at.is_(None),
                ).with_for_update()
            )).scalar_one_or_none()
            if row is None:
                return False
            now = datetime.utcnow()
            row.deleted_at = now
            attached = (await session.execute(
                select(ConversationMessage).where(
                    ConversationMessage.session_id == session_uuid,
                    ConversationMessage.parent_message_id == message_uuid,
                    ConversationMessage.role == "tool",
                    ConversationMessage.deleted_at.is_(None),
                )
            )).scalars().all()
            for tool in attached:
                tool.deleted_at = now
            await session.commit()
            return True
        except Exception:
            await session.rollback()
            raise
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def restore_message(self, session_id: str, message_id: str) -> Optional[ConversationMessage]:
        """Clear ``deleted_at`` on a message (and tool rows tombstoned with it).

        Idempotent: restoring an already-visible message returns the row without error.
        """
        session = await self._get_session()
        try:
            session_uuid, message_uuid = uuid.UUID(session_id), uuid.UUID(message_id)
            row = (await session.execute(
                select(ConversationMessage).where(
                    ConversationMessage.id == message_uuid,
                    ConversationMessage.session_id == session_uuid,
                ).with_for_update()
            )).scalar_one_or_none()
            if row is None:
                return None
            if row.deleted_at is None:
                return row
            deleted_stamp = row.deleted_at
            row.deleted_at = None
            attached = (await session.execute(
                select(ConversationMessage).where(
                    ConversationMessage.session_id == session_uuid,
                    ConversationMessage.parent_message_id == message_uuid,
                    ConversationMessage.role == "tool",
                    ConversationMessage.deleted_at == deleted_stamp,
                )
            )).scalars().all()
            for tool in attached:
                tool.deleted_at = None
            await session.commit()
            return row
        except Exception:
            await session.rollback()
            raise
        finally:
            if not self._session:
                await _close_owned_session(session)

    async def count_unread_messages_for_sessions(
        self,
        session_ids: list[uuid.UUID],
        *,
        viewer_user_id: Optional[str],
        last_read_at_by_session: Optional[Dict[str, Optional[datetime]]] = None,
    ) -> Dict[uuid.UUID, int]:
        """Count unread visible messages per session for ``viewer_user_id``.

        Counts non-deleted messages created after ``last_read_at`` that are either:
        - human messages (``role == 'user'``) sent by someone else, or
        - assistant replies (``role == 'assistant'``) invoked by ``viewer_user_id``.
        """
        counts: Dict[uuid.UUID, int] = {sid: 0 for sid in session_ids}
        viewer = str(viewer_user_id or "").strip()
        if not session_ids or not viewer:
            return counts
        fences = last_read_at_by_session or {}
        session = await self._get_session()
        try:
            rows = (await session.execute(
                select(
                    ConversationMessage.session_id,
                    ConversationMessage.role,
                    ConversationMessage.sender_id,
                    ConversationMessage.message_metadata,
                    ConversationMessage.created_at,
                ).where(
                    ConversationMessage.session_id.in_(session_ids),
                    ConversationMessage.deleted_at.is_(None),
                    ConversationMessage.role.in_(("user", "assistant")),
                )
            )).all()
            for sid, role, sender_id, metadata, created_at in rows:
                fence = fences.get(str(sid))
                if fence is not None and created_at is not None and created_at <= fence:
                    continue
                if role == "user":
                    if str(sender_id or "").strip() != viewer:
                        counts[sid] = counts.get(sid, 0) + 1
                elif role == "assistant":
                    invoker = (
                        str(metadata.get("invoker_user_id") or "").strip()
                        if isinstance(metadata, dict)
                        else ""
                    )
                    if invoker == viewer:
                        counts[sid] = counts.get(sid, 0) + 1
            return counts
        finally:
            if not self._session:
                await _close_owned_session(session)


def can_delete_message(
    session_obj: Any,
    message: Any,
    user_info: Optional[Dict[str, Any]],
) -> bool:
    """Single source of truth for whether ``user_info`` may delete or restore ``message``."""

    if not user_info:
        return False
    if str(user_info.get("role") or "").strip().lower() == "admin":
        return True
    actor_id = str(user_info.get("id") or "").strip()
    if not actor_id:
        return False

    msg_role = str(getattr(message, "role", "") or "").strip().lower()
    sender_id = str(getattr(message, "sender_id", "") or "").strip()
    owner_id = str(getattr(session_obj, "user_id", "") or "").strip()

    def _is_solo_non_group_owner() -> bool:
        if bool(getattr(session_obj, "is_group_chat", False)) or owner_id != actor_id:
            return False
        participants = getattr(session_obj, "participants", None) or []
        human_ids = {
            str(getattr(p, "participant_id", "") or "").strip()
            for p in participants
            if getattr(p, "participant_type", None) == "user"
            and getattr(p, "status", None) == "joined"
            and str(getattr(p, "participant_id", "") or "").strip()
        }
        return not human_ids or human_ids == {actor_id}

    if msg_role == "user":
        if sender_id:
            return sender_id == actor_id
        return owner_id == actor_id

    if msg_role == "assistant":
        metadata = getattr(message, "message_metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        invoker_id = str(metadata.get("invoker_user_id") or "").strip()
        if invoker_id and invoker_id == actor_id:
            return True
        return _is_solo_non_group_owner()

    return _is_solo_non_group_owner()


# Convenience function to get repository instance
def get_conversation_repository() -> ConversationRepository:
    """Get a ConversationRepository instance"""
    return ConversationRepository()
