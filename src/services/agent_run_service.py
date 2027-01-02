"""Service layer for durable agent run tracking."""

from __future__ import annotations

import asyncio
import random
import hashlib
import inspect
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Mapping
from contextvars import ContextVar, Token
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict

from sqlalchemy import and_, case, delete, desc, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..memory.database import get_database_manager
from ..memory.project_repository import ProjectRepository
from ..memory.models import (
    Agent,
    AgentProjectGrant,
    AgentRevision,
    AgentRun,
    AgentRunEvent,
    AgentRunToolCall,
    AgentExecutionBinding,
    AgentWorkEvent,
    AgentWorkItem,
    ConversationMessage,
    ConversationSession,
    Task,
    User,
)
from ..memory.models.operations import _normalized_security_key, sanitize_source_url
from .agent_capabilities import AGENT_CAPABILITY_CATALOG
from .agent_resource_mutations import (
    DOCS_MUTATION_OPERATIONS,
    TASK_MUTATION_OPERATIONS,
    build_agent_resource_mutations,
)
from .agent_run_operation_identity import canonical_event_operation_key
from ..utils.db_deadlock import is_database_deadlock
from ..utils.uuid_utils import parse_uuid

logger = logging.getLogger(__name__)

_EXPECTED_AGENT_OMITTED = object()
_CLI_DEFAULT_MODEL_ALIAS_PROVIDERS = frozenset(
    {"claude-cli", "codex-cli", "grok-cli", "antigravity-cli"}
)
RUN_TERMINAL_STATUSES = {"succeeded", "failed", "cancelled"}
RUN_ACTIVE_STATUSES = {"queued", "running", "awaiting_approval", "uncertain"}
_current_agent_run_id: ContextVar[str | None] = ContextVar(
    "aoitalk_current_agent_run_id",
    default=None,
)
_DISPATCH_PROCESS_ID = str(uuid.uuid4())
MAX_CLIENT_MESSAGE_ID_LENGTH = 512
DISPATCH_OUTBOX_RETENTION_SECONDS = 7 * 24 * 60 * 60
# Dispatch attempts are intentionally bounded.  Existing callers may still
# release a lease for an immediate retry; once this ceiling is reached the
# row is dead-lettered and the AgentRun is terminalized instead of looping
# forever after a restart.
DISPATCH_MAX_ATTEMPTS = 5
DISPATCH_DEADLETTER_STATUS = "deadletter"
_AGENT_RUN_USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cached_tokens",
    "total_tokens",
    "cost_micros",
)
_RESOURCE_MUTATION_TOOL_NAMES = frozenset(
    (*TASK_MUTATION_OPERATIONS, *DOCS_MUTATION_OPERATIONS)
)








def _monotonic_activity(value):
    """Advance a session activity marker without regressing concurrent work."""
    return case(
        (ConversationSession.last_activity.is_(None), value),
        (ConversationSession.last_activity < value, value),
        else_=ConversationSession.last_activity,
    )


class DispatchConflictError(ValueError):
    """An idempotency key was reused by another principal or request."""

    code = "dispatch_conflict"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        self.code = str(code or self.code)
        super().__init__(message)


class AgentChatAdmissionError(ValueError):
    """Typed, API-safe Chat Agent admission denial."""

    def __init__(self, message: str, *, code: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _check_expected_agent_binding(
    conversation: Any,
    *,
    expected_agent_id: Any = _EXPECTED_AGENT_OMITTED,
    expected_agent_provided: bool | None = None,
) -> None:
    """Fence an optional client observation against the locked session row."""

    provided = (
        expected_agent_id is not _EXPECTED_AGENT_OMITTED
        if expected_agent_provided is None
        else bool(expected_agent_provided)
    )
    if not provided:
        return
    expected = None
    if expected_agent_id not in (None, ""):
        expected = parse_uuid(expected_agent_id)
        if expected is None:
            raise AgentChatAdmissionError(
                "invalid expected_agent_id",
                code="agent_admission_invalid",
            )
    canonical = parse_uuid(getattr(conversation, "agent_id", None))
    if canonical != expected:
        if expected is None:
            # A sender that observed no Agent (an older Mobile build, or a
            # session the Server later gave the owner's default Agent) stays
            # valid against the marked implicit default.  The marker is dropped
            # by any explicit bind/unbind, so a user-chosen Agent still fences.
            from .conversation_agent_service import implicit_default_chat_agent_id

            if implicit_default_chat_agent_id(
                canonical, getattr(conversation, "context", None)
            ):
                return
        raise DispatchConflictError(
            "conversation Agent binding changed",
            code="agent_binding_changed",
        )


def _mutation_confirmation_for_tool(
    tool_name: str,
    requested: bool,
    success: bool,
) -> bool:
    """Classify durable mutation tools even when stream results omit the flag.

    Some live tool streams do not include ``mutation_confirmed`` in their
    result payload. The tool name is the authoritative audit classification;
    success is persisted separately and still gates card extraction.
    """

    normalized_name = str(tool_name or "").rsplit(".", 1)[-1].strip().lower()
    return bool(requested) or (
        bool(success) and normalized_name in _RESOURCE_MUTATION_TOOL_NAMES
    )


def _normalized_agent_run_usage(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    usage: dict[str, int] = {}
    for key in _AGENT_RUN_USAGE_FIELDS:
        raw = value.get(key)
        if raw is None:
            continue
        try:
            usage[key] = max(0, int(raw))
        except (TypeError, ValueError):
            continue
    if not usage:
        return None
    if isinstance(value.get("output_includes_reasoning"), bool):
        usage["output_includes_reasoning"] = value[
            "output_includes_reasoning"
        ]
    if value.get("total_tokens_source") in {"reported", "derived", "mixed"}:
        usage["total_tokens_source"] = value["total_tokens_source"]
    reasoning_is_separate = not bool(
        usage.get("output_includes_reasoning", False)
    )
    usage.setdefault(
        "total_tokens",
        usage.get("input_tokens", 0)
        + usage.get("output_tokens", 0)
        + (
            usage.get("reasoning_tokens", 0)
            if reasoning_is_separate
            else 0
        ),
    )
    return usage


def _merge_agent_run_usage(
    current: dict[str, Any] | None,
    incoming: dict[str, Any],
) -> dict[str, Any]:
    left = _normalized_agent_run_usage(current) or {}
    right = _normalized_agent_run_usage(incoming) or {}
    merged: dict[str, Any] = {
        key: int(left.get(key, 0)) + int(right.get(key, 0))
        for key in _AGENT_RUN_USAGE_FIELDS
    }
    left_flag = left.get("output_includes_reasoning")
    right_flag = right.get("output_includes_reasoning")
    if isinstance(left_flag, bool) and isinstance(right_flag, bool):
        if left_flag == right_flag:
            merged["output_includes_reasoning"] = left_flag
    elif isinstance(right_flag, bool):
        merged["output_includes_reasoning"] = right_flag
    elif isinstance(left_flag, bool):
        merged["output_includes_reasoning"] = left_flag
    left_source = left.get("total_tokens_source")
    right_source = right.get("total_tokens_source")
    usage_sources = {"reported", "derived", "mixed"}
    if left_source in usage_sources and right_source in usage_sources:
        merged["total_tokens_source"] = (
            left_source if left_source == right_source else "mixed"
        )
    elif right_source in usage_sources:
        merged["total_tokens_source"] = right_source
    elif left_source in usage_sources:
        merged["total_tokens_source"] = left_source
    return merged


def dispatch_client_message_key(client_message_id: str) -> str:
    """Normalize a bounded client id into a fixed-width DB key."""
    normalized = str(client_message_id or "").strip()
    if not normalized:
        raise ValueError("client_message_id is required")
    if len(normalized) > MAX_CLIENT_MESSAGE_ID_LENGTH:
        raise ValueError("client_message_id is too long")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

# edition:personal begin media
_SPOTIFY_TOOL_NAMES = frozenset(
    {
        "setup_spotify_auth", "set_spotify_auth_code", "search_spotify_activity",
        "get_spotify_activity_stats", "get_recent_spotify_activity",
        "get_spotify_listening_patterns", "search_spotify_music",
        "play_spotify_track", "play_song_now", "queue_song", "pause_spotify",
        "skip_spotify_track", "previous_track", "get_spotify_status", "show_queue",
        "clear_spotify_queue", "remove_from_queue", "get_spotify_user_playlists",
        "create_playlist", "create_playlist_from_queue", "add_tracks_to_playlist",
        "add_queue_to_playlist", "add_playlist_to_queue", "remove_tracks_from_playlist",
        "play_playlist",
    }
)
# edition:personal end media

DIRECT_TOOL_LABELS = {
    "web_search": "Web検索",
    "search_web": "Web検索",
    "web_fetch": "Webページ取得",
    "web_map": "サイトURL探索",
    "web_crawl": "サイトクロール",
    "web_follow_links": "リンク追跡",
    "shell_command": "シェルコマンド",
    "deep_research": "Deep Research",
    "get_weather": "天気",
    "get_weather_info": "天気",
    "get_current_time": "現在時刻",
    "calculate": "計算",
    "create_task": "タスク作成",
    "update_task": "タスク更新",
    "list_tasks": "タスク取得",
    "list_project_information": "案件情報参照",
    "get_project_context": "案件コンテキスト参照",
    "list_record_tables": "台帳参照",
    "read_file": "ファイル読み取り",
    "write_file": "ファイル書き込み",
    "execute_code": "コード実行",
    "generate_image": "画像生成",
    "media_assistant": "メディア連携",
}

SENSITIVE_TOOL_RESULT_NAMES = {
    "webex_get_thread",
    "webex_search_messages",
}
SENSITIVE_TOOL_RESULT_MARKER = (
    "[Webexメッセージ本文は一時利用のため実行履歴へ保存しません]"
)
AUDIT_REDACTED_MARKER = "[REDACTED]"
AUDIT_REDACTION_FAILED_MARKER = "[REDACTED_UNAVAILABLE]"
# Cloud Advisor is a read-only advisory capability.  Its response is useful
# to the live parent, but the durable AgentRun/audit surfaces must retain only
# routing and outcome metadata.  Keep the run-type check narrow so ordinary
# Chat history remains available for display.
_STATUS_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_STATUS_LOCKS_GUARD = threading.Lock()


class _RunStatusDeadlock(Exception):
    """A Run status transaction lost a database deadlock and may be retried."""


_RUN_STATUS_DEADLOCK_ATTEMPTS = 4

# Terminal statuses this process has persisted, keyed by run id.  The chat
# scheduler reads it after a generation callback returns so it can announce the
# durable outcome over WebSocket without another database round trip.
_RECENT_TERMINAL_RUN_STATUS: dict[str, str] = {}
_RECENT_TERMINAL_RUN_STATUS_GUARD = threading.Lock()
_RECENT_TERMINAL_RUN_STATUS_LIMIT = 1024


def _remember_terminal_run_status(run: Any) -> None:
    if not isinstance(run, Mapping):
        return
    status = str(run.get("status") or "").casefold()
    run_id = str(run.get("id") or "").strip()
    if not run_id or status not in RUN_TERMINAL_STATUSES:
        return
    with _RECENT_TERMINAL_RUN_STATUS_GUARD:
        _RECENT_TERMINAL_RUN_STATUS.pop(run_id, None)
        _RECENT_TERMINAL_RUN_STATUS[run_id] = status
        while len(_RECENT_TERMINAL_RUN_STATUS) > _RECENT_TERMINAL_RUN_STATUS_LIMIT:
            _RECENT_TERMINAL_RUN_STATUS.pop(next(iter(_RECENT_TERMINAL_RUN_STATUS)))


def recent_terminal_run_status(run_id: str | None) -> str | None:
    """Return the terminal status this process persisted for ``run_id``."""

    key = str(run_id or "").strip()
    if not key:
        return None
    with _RECENT_TERMINAL_RUN_STATUS_GUARD:
        return _RECENT_TERMINAL_RUN_STATUS.get(key)


def _status_lock(run_id: uuid.UUID) -> asyncio.Lock:
    """Serialize same-run status transitions in one event loop."""

    loop_id = id(asyncio.get_running_loop())
    key = (loop_id, str(run_id))
    with _STATUS_LOCKS_GUARD:
        lock = _STATUS_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _STATUS_LOCKS[key] = lock
        return lock


def _release_status_lock(run_id: uuid.UUID, lock: asyncio.Lock) -> None:
    """Release and prune an idle per-run lock cache entry."""

    lock.release()
    key = (id(asyncio.get_running_loop()), str(run_id))
    waiters = getattr(lock, "_waiters", None)
    with _STATUS_LOCKS_GUARD:
        if (
            _STATUS_LOCKS.get(key) is lock
            and not lock.locked()
            and not waiters
        ):
            _STATUS_LOCKS.pop(key, None)


def _validate_typed_agent_actor(*, user_id: str | None, agent_row: Any | None = None) -> None:
    """Keep Agent identity separate from the human user id."""
    if user_id and agent_row is not None:
        candidate = parse_uuid(user_id)
        if candidate is not None and getattr(agent_row, "id", None) == candidate:
            raise ValueError("Agent IDs must not be stored in user_id")


def _validate_manifest_bindings(
    manifest: Dict[str, Any] | None,
    *,
    agent_id: uuid.UUID | None,
    revision_id: uuid.UUID | None,
    task_id: uuid.UUID | None,
    project_id: uuid.UUID | None,
    work_item_id: uuid.UUID | None = None,
) -> None:
    """Ensure a metadata manifest cannot claim a different typed target."""

    if not isinstance(manifest, dict):
        return
    for key, expected in (
        ("agent_id", agent_id),
        ("agent_revision_id", revision_id),
        ("task_id", task_id),
        ("work_item_id", work_item_id),
        ("project_id", project_id),
    ):
        raw = manifest.get(key)
        if raw in (None, ""):
            continue
        parsed = parse_uuid(raw)
        if parsed is None or expected is None or parsed != expected:
            raise ValueError(f"execution manifest {key} does not match typed run binding")


async def _pin_session_agent_binding(
    session: Any,
    conversation: Any,
    *,
    user_id: str | None,
    requested_agent_id: str | None = None,
    requested_revision_id: str | None = None,
    config: Any | None = None,
    _fresh_run: bool = False,
    _existing_run: Any = None,
    turn_route_override: Mapping[str, Any] | None = None,
) -> tuple[uuid.UUID | None, uuid.UUID | None, Any | None]:
    """Create one exact immutable P2 turn snapshot in the caller transaction."""

    # A shared-group turn pins the selected participant agent, never the
    # canonical session Agent.  Group sessions have no canonical binding,
    # so the selected agent's exact revision snapshot is pinned per turn
    # without touching ``conversation.agent_id`` (contract §2).  The
    # returned agent/revision become the run's typed identity, so the
    # executor runs the selected agent instead of the canonical default.
    if getattr(conversation, "is_group_chat", False) and requested_agent_id:
        from .conversation_agent_service import pin_group_turn_binding

        group_actor_uuid = parse_uuid(user_id)
        if group_actor_uuid is None:
            raise AgentChatAdmissionError(
                "Chat Agent binding requires a canonical human actor",
                code="agent_authorization_denied",
            )
        group_binding = await pin_group_turn_binding(
            db_session=session,
            session_id=conversation.id,
            agent_id=requested_agent_id,
            agent_revision_id=requested_revision_id,
            actor_user_id=group_actor_uuid,
            config=config,
            turn_route_override=turn_route_override,
        )
        if not getattr(group_binding, "binding_id", None) or not getattr(
            group_binding, "snapshot_hash", None
        ):
            raise AgentChatAdmissionError(
                "conversation Agent binding snapshot is incomplete",
                code="agent_binding_changed",
            )
        group_agent = parse_uuid(getattr(group_binding, "agent_id", None))
        group_revision = parse_uuid(
            getattr(group_binding, "agent_revision_id", None)
        )
        if group_agent is None or group_revision is None:
            raise AgentChatAdmissionError(
                "conversation Agent binding snapshot is incomplete",
                code="agent_binding_changed",
            )
        return group_agent, group_revision, group_binding
    canonical_agent_id = getattr(conversation, "agent_id", None)
    if canonical_agent_id is None:
        if requested_agent_id:
            raise DispatchConflictError(
                "session Agent binding is required for chat execution",
                code="agent_binding_changed",
            )
        if getattr(conversation, "group_character_names", None):
            return None, None, None
        from .agent_private_provisioning import AgentPrivateProvisioningService

        provisioned = await AgentPrivateProvisioningService(config=config).ensure_default_chat_agent(
            getattr(conversation, "user_id", None), session_factory=session,
        )
        canonical_agent_id = parse_uuid(provisioned["agent"]["id"])
        conversation.agent_id = canonical_agent_id
        from .conversation_agent_service import mark_implicit_default_chat_agent

        mark_implicit_default_chat_agent(conversation, canonical_agent_id)
        await session.flush()
    from .conversation_agent_service import pin_conversation_agent_turn

    actor_uuid = parse_uuid(user_id)
    if actor_uuid is None:
        raise AgentChatAdmissionError(
            "Chat Agent binding requires a canonical human actor",
            code="agent_authorization_denied",
        )
    actor = await session.get(User, actor_uuid)
    if actor is None or not bool(getattr(actor, "is_active", True)):
        raise AgentChatAdmissionError(
            "Chat Agent binding actor is unavailable",
            code="agent_authorization_denied",
        )
    actor_role = str(getattr(actor, "role", "") or "") or None
    agent = await session.get(Agent, parse_uuid(canonical_agent_id), populate_existing=True, with_for_update=True)
    if agent is None or str(getattr(agent, "state", "")) != "active":
        raise AgentChatAdmissionError(
            "conversation Agent is not active",
            code="agent_authorization_denied",
        )
    project_id = getattr(conversation, "project_id", None)
    if project_id is not None:
        human_read = await ProjectRepository.has_permission(
            session,
            project_id=project_id,
            user_id=actor_uuid,
            permission="read",
        )
        if not human_read:
            raise AgentChatAdmissionError(
                "human project read permission is required",
                code="human_project_read_denied",
            )
        grant = await session.scalar(
            select(AgentProjectGrant).where(
                AgentProjectGrant.agent_id == agent.id,
                AgentProjectGrant.project_id == project_id,
                AgentProjectGrant.state == "active",
            )
        )
        now = datetime.utcnow()
        from .agent_private_provisioning import is_default_chat_agent

        owner_default_chat = (
            str(actor_uuid) == str(getattr(conversation, "user_id", None))
            and is_default_chat_agent(agent, actor_uuid)
        )
        if not owner_default_chat and (
            grant is None
            or (grant.active_from is not None and grant.active_from > now)
            or (grant.active_until is not None and grant.active_until < now)
            or not bool((grant.permissions or {}).get("read"))
        ):
            # A fresh server admission reads the stable Agent field; a resumed
            # Run may only use its own intact persisted snapshot.
            from .agent_authority import AgentAuthorityResolver, run_permission_controls_snapshot
            candidate_revision = (await session.get(AgentRevision, parse_uuid(requested_revision_id))
                if requested_revision_id else await session.scalar(select(AgentRevision).where(
                    AgentRevision.agent_id == agent.id).order_by(AgentRevision.version.desc()).limit(1)))
            snapshot = False if _fresh_run else run_permission_controls_snapshot(_existing_run)
            if _existing_run is not None and (str(_existing_run.user_id or "") != str(actor_uuid)
                    or _existing_run.session_id != conversation.id or _existing_run.agent_id != agent.id
                    or candidate_revision is None or _existing_run.agent_revision_id != candidate_revision.id
                    or _existing_run.project_id != project_id):
                snapshot = True
            decision = await AgentAuthorityResolver(config=config).resolve(session=session, agent_id=agent.id,
                revision_id=candidate_revision.id if candidate_revision is not None else None,
                actor_user_id=actor_uuid, project_id=project_id,
                permission_controls_snapshot=snapshot, required_capability="workspace_read")
            if candidate_revision is None or not decision.allowed or decision.permission_controls_enabled is not False:
                raise AgentChatAdmissionError(
                    "current Agent project grant is required",
                    code="agent_permission_denied",
                )

    binding = await pin_conversation_agent_turn(
        db_session=session,
        session_id=conversation.id,
        agent_id=requested_agent_id,
        agent_revision_id=requested_revision_id,
        actor_user_id=actor_uuid,
        actor_role=actor_role,
        config=config,
        turn_route_override=turn_route_override,
    )
    if not getattr(binding, "binding_id", None) or not getattr(binding, "snapshot_hash", None):
        raise AgentChatAdmissionError(
            "conversation Agent binding snapshot is incomplete",
            code="agent_binding_changed",
        )
    resolved_agent = parse_uuid(getattr(binding, "agent_id", None))
    resolved_revision = parse_uuid(getattr(binding, "agent_revision_id", None))
    if resolved_agent is None or resolved_revision is None:
        raise AgentChatAdmissionError(
            "conversation Agent binding snapshot is incomplete",
            code="agent_binding_changed",
        )
    return resolved_agent, resolved_revision, binding


async def _resolve_existing_binding(
    session: Any,
    run: AgentRun,
    *,
    config: Any | None = None,
) -> Any:
    """Resolve an existing run's exact snapshot without creating a new row."""

    from .conversation_agent_service import ConversationAgentService

    metadata = run.run_metadata if isinstance(run.run_metadata, Mapping) else {}
    evidence = metadata.get("agent_binding") if isinstance(metadata, Mapping) else {}
    binding_id = evidence.get("binding_id") if isinstance(evidence, Mapping) else None
    if not run.session_id or not run.agent_id or not run.agent_revision_id:
        raise AgentChatAdmissionError(
            "typed Chat Agent run binding is incomplete",
            code="agent_binding_changed",
        )
    binding = await ConversationAgentService(config=config).resolve_execution_binding(
        session_id=run.session_id,
        agent_id=run.agent_id,
        agent_revision_id=run.agent_revision_id,
        binding_id=binding_id,
        db_session=session,
    )
    if not getattr(binding, "binding_id", None) or not getattr(binding, "snapshot_hash", None):
        raise AgentChatAdmissionError(
            "existing Chat Agent binding snapshot is incomplete",
            code="agent_binding_changed",
        )
    return binding


def _binding_audit_projection(binding: Any) -> dict[str, Any]:
    """Return bounded immutable binding evidence for an AgentRun row."""

    if binding is None:
        return {}
    to_dict = getattr(binding, "to_dict", None)
    raw = to_dict(include_prose=False) if callable(to_dict) else {}
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, Any] = {}
    for key in (
        "id",
        "session_id",
        "agent_id",
        "agent_revision_id",
        "revision_version",
        "revision_content_hash",
        "snapshot_hash",
        "route_snapshot",
    ):
        if raw.get(key) not in (None, ""):
            result[key if key != "id" else "binding_id"] = raw.get(key)
    return result


def _activity_timestamp(value: Any) -> str | None:
    """Normalize legacy UTC-naive timestamps for activity consumers."""

    if value in (None, ""):
        return None
    parsed = value if isinstance(value, datetime) else None
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
CLOUD_ADVISOR_TOOL_NAME = "consult_cloud_advisor"
# 本文を永続の監査に残さないクラウド向けの道具。
_CLOUD_EGRESS_TOOL_NAMES = frozenset({CLOUD_ADVISOR_TOOL_NAME, "request_cloud_work"})
CLOUD_ADVISOR_CONTENT_REDACTED_MARKER = "[Cloud Advisor content withheld]"
_CLOUD_ADVISOR_CONTENT_KEYS = frozenset(
    {
        "advisory_text",
        "assistant_response",
        "answer",
        "body",
        "candidate_payload",
        "content",
        "context",
        "context_snapshot",
        "final_payload",
        "input",
        "instructions",
        "message",
        "messages",
        "model_transcript",
        "original_payload",
        "output",
        "output_text",
        "prompt",
        "query",
        "raw_context",
        "raw_prompt",
        "raw_reply",
        "raw_response",
        "reply",
        "response",
        "response_text",
        "text",
        "transcript",
    }
)
_CLOUD_ADVISOR_CONTENT_KEYS_COMPACT = frozenset(
    key.replace("_", "") for key in _CLOUD_ADVISOR_CONTENT_KEYS
)
_TOOL_AUDIT_ARGUMENT_KEYS = frozenset({"tool_args", "arguments", "args"})
_TOOL_AUDIT_RESULT_KEYS = frozenset({"tool_result", "result", "output", "stderr", "error"})
_TOOL_AUDIT_CORRELATION_KEYS = frozenset(
    {
        "tool",
        "tool_name",
        "name",
        "operation_id",
        "tool_call_id",
        "call_id",
        "id",
        "status",
        "state",
        "success",
        "successful",
        "ok",
        "succeeded",
    }
)
_TOOL_AUDIT_ID_KEYS = frozenset(
    {"operation_id", "tool_call_id", "call_id", "id"}
)

# Operations tool calls can carry untrusted external source snapshots and
# application bodies.  These values may be needed transiently by the tool,
# but must not be written to AgentRun arguments/events/transcripts.  Matching
# is deliberately scoped to ``operations_*`` tool names so unrelated tools'
# ordinary ``text``/``body`` fields remain untouched.
OPERATIONS_TOOL_NAME_PREFIX = "operations_"
OPERATIONS_REDACTED_VALUE = "[Operations protected body redacted]"
_OPERATIONS_PROTECTED_FIELD_NAMES = frozenset(
    {
        "source_text",
        "raw_source",
        "source_body",
        "external_body",
        "application_message",
        "message",
        "raw_body",
        "response_body",
        "credential",
        "credential_ref",
        "credentials",
        "password",
        "passphrase",
        "secret",
        "token",
        "access_token",
        "auth_token",
        "session_token",
        "refresh_token",
        "api_key",
        "saml_response",
        "relay_state",
        "authorization",
        "cookie",
        "cookies",
        "browser_data",
        "browser_state",
        "browser_context",
    }
)
_OPERATIONS_PROTECTED_FIELD_NAMES_COMPACT = frozenset(
    name.replace("_", "") for name in _OPERATIONS_PROTECTED_FIELD_NAMES
)
_OPERATIONS_URL_FIELD_NAMES = frozenset({"source_url", "remote_url", "url"})
_OPERATIONS_URL_FIELD_NAMES_COMPACT = frozenset(
    name.replace("_", "") for name in _OPERATIONS_URL_FIELD_NAMES
)


def _is_operations_tool_name(value: Any) -> bool:
    """Return whether a name belongs to the direct Operations tool family."""

    normalized = str(value or "").strip().rsplit(".", 1)[-1].casefold()
    return normalized.startswith(OPERATIONS_TOOL_NAME_PREFIX)


def _operations_protected_field(key: Any) -> bool:
    normalized, compact = _normalized_security_key(key)
    if (
        normalized in _OPERATIONS_PROTECTED_FIELD_NAMES
        or compact in _OPERATIONS_PROTECTED_FIELD_NAMES_COMPACT
    ):
        return True
    # Provider payloads occasionally use a qualified key (for example
    # ``provider_access_token``).  Keep this matching narrow and avoid broad
    # words such as ``status`` or ``summary`` that are safe audit metadata.
    return any(
        marker in normalized
        for marker in (
            "credential",
            "access_token",
            "refresh_token",
            "api_key",
            "password",
            "passphrase",
            "secret",
            "cookie",
            "browser_",
            "raw_source",
            "source_text",
            "source_body",
            "external_body",
            "application_message",
            "response_body",
        )
    )


def _operations_url_field(key: Any) -> bool:
    """Return whether a field is an Operations URL boundary."""

    normalized, compact = _normalized_security_key(key)
    return (
        normalized in _OPERATIONS_URL_FIELD_NAMES
        or compact in _OPERATIONS_URL_FIELD_NAMES_COMPACT
    )


def _durable_operations_url(value: Any) -> Any:
    """Canonicalize a durable Operations URL or replace it with a marker."""

    if value is None:
        return None
    if not isinstance(value, str):
        return OPERATIONS_REDACTED_VALUE
    normalized = sanitize_source_url(value)
    return normalized if normalized is not None else OPERATIONS_REDACTED_VALUE


def _operations_tool_name_from_mapping(value: dict[str, Any]) -> str:
    for key in ("tool", "tool_name", "name"):
        candidate = value.get(key)
        if _is_operations_tool_name(candidate):
            return _clean_tool_name(candidate)
    for nested_key in ("tool_result", "tool_call", "call", "function"):
        nested = value.get(nested_key)
        if isinstance(nested, dict):
            candidate = _operations_tool_name_from_mapping(nested)
            if candidate:
                return candidate
    return ""


def _redact_operations_value(value: Any, *, tool_name: str) -> Any:
    """Recursively redact protected Operations fields in a JSON value."""

    if isinstance(value, list):
        return [
            _redact_operations_value(item, tool_name=tool_name)
            for item in value
        ]
    if isinstance(value, str):
        # Event/tool adapters sometimes serialize a result object one level
        # earlier than the durable boundary.  Decode only JSON objects/arrays;
        # ordinary status/summary strings remain unchanged.
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return value
        if isinstance(parsed, (dict, list)):
            return _redact_operations_value(parsed, tool_name=tool_name)
        return value
    if not isinstance(value, dict):
        return value
    return {
        str(key): (
            OPERATIONS_REDACTED_VALUE
            if _operations_protected_field(key)
            else _durable_operations_url(item)
            if _operations_url_field(key)
            else _redact_operations_value(item, tool_name=tool_name)
        )
        for key, item in value.items()
    }


def _redact_operations_json_arguments(value: Any, *, tool_name: str) -> Any:
    """Redact an Operations function argument object or JSON string."""

    if isinstance(value, (dict, list)):
        safe_value, ok = _safe_audit_redact(value)
        if not ok:
            return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}
        return _redact_operations_value(safe_value, tool_name=tool_name)
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        # Even an unstructured Operations string may contain a labelled or
        # bearer credential, so apply the generic value redactor before
        # returning it.  Structural field projection is only possible for
        # decoded object/array arguments.
        safe_value, ok = _safe_audit_redact(value)
        return safe_value if ok else AUDIT_REDACTION_FAILED_MARKER
    safe_value, ok = _safe_audit_redact(parsed)
    if not ok:
        return AUDIT_REDACTION_FAILED_MARKER
    redacted = _redact_operations_value(safe_value, tool_name=tool_name)
    try:
        return json.dumps(redacted, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return OPERATIONS_REDACTED_VALUE


def set_current_agent_run_id(run_id: str | None) -> Token:
    return _current_agent_run_id.set(str(run_id) if run_id else None)


def reset_current_agent_run_id(token: Token) -> None:
    _current_agent_run_id.reset(token)


def get_current_agent_run_id() -> str | None:
    return _current_agent_run_id.get()


def _jsonable(value: Any) -> Any:
    if value is None:
        return {}
    try:
        return json.loads(json.dumps(value, default=str, ensure_ascii=False))
    except Exception:
        return {"value": str(value)}


def _validated_context_manifest_ref(value: Any) -> dict[str, Any] | None:
    """Return hash-only validated ContextManifest metadata.

    AgentRun records must remain useful for reproducibility without becoming a
    second authority or persisting prompt/context bodies.  The existing
    ContextManifest validator is the only authority for shape/version/hash
    validation; this projection retains only hashes and bounded counters.
    """

    if not isinstance(value, dict):
        return None
    try:
        from ..llm.context_snapshot import validate_context_manifest_metadata

        manifest = validate_context_manifest_metadata(value)
    except Exception:
        manifest = None
    if not isinstance(manifest, dict):
        # Accept an already projected ref (for idempotent retries) but never
        # treat arbitrary provider metadata as a valid manifest.
        manifest_hash = str(value.get("manifest_hash") or "").strip()
        reproducibility = value.get("reproducibility_hashes")
        evidence_hashes = value.get("evidence_hashes")

        def valid_hash(item: Any) -> bool:
            text = str(item or "").strip()
            return (
                len(text) == 71
                and text.startswith("sha256:")
                and all(character in "0123456789abcdef" for character in text[7:].lower())
            )

        if (
            not valid_hash(manifest_hash)
            or not isinstance(reproducibility, dict)
            or not isinstance(evidence_hashes, (list, tuple))
        ):
            return None
        clean_reproducibility = {
            str(key): str(item)
            for key, item in reproducibility.items()
            if str(key) and valid_hash(item)
        }
        clean_evidence = sorted(
            {
                str(item).strip()
                for item in evidence_hashes
                if valid_hash(item)
            }
        )[:512]
        return {
            "manifest_hash": manifest_hash,
            "reproducibility_hashes": clean_reproducibility,
            "evidence_hashes": clean_evidence,
            "evidence_count": len(clean_evidence),
        }

    evidence = manifest.get("evidence")
    evidence_hashes: list[str] = []
    if isinstance(evidence, list):
        for item in evidence:
            if isinstance(item, dict):
                value_hash = item.get("locator_hash") or item.get("ref_hash")
                if value_hash:
                    evidence_hashes.append(str(value_hash))
    reproducibility = manifest.get("reproducibility_hashes")
    if not isinstance(reproducibility, dict):
        reproducibility = {}
    return {
        "schema_version": str(manifest.get("schema_version") or ""),
        "manifest_hash": str(manifest.get("manifest_hash") or ""),
        "reproducibility_hashes": {
            str(key): str(item)
            for key, item in reproducibility.items()
            if str(key) and str(item)
        },
        "evidence_hashes": sorted(set(evidence_hashes))[:512],
        "evidence_count": len(evidence_hashes),
    }


_EXECUTION_MANIFEST_ALLOWED_KEYS = frozenset(
    {
        "schema_version",
        "agent_id",
        "agent_revision_id",
        "agent_revision_version",
        "permission_controls_enabled",
        "capabilities",
        "project_id",
        "task_id",
        "work_item_id",
        "persona_id",
        "workspace_access",
        "network_access",
        "run_scope_hash",
        "authority_hash",
        "source",
        "route_snapshot",
    }
)
_EXECUTION_MANIFEST_SECRET_MARKERS = frozenset(
    {"secret", "token", "password", "credential", "api_key", "cookie", "environment", "env"}
)


def _bounded_execution_manifest(value: Any) -> dict[str, Any] | None:
    """Project a trusted execution manifest to bounded, secret-free metadata.

    The manifest is reproducibility evidence, not a second authority.  Only
    known scalar/list fields and hash-like identifiers are retained; arbitrary
    provider configuration, credentials, paths, and environment values are
    dropped.  Invalid input returns ``None`` rather than being persisted.
    """

    if not isinstance(value, dict) or len(value) > 32:
        return None
    clean: dict[str, Any] = {}
    for raw_key, raw_item in value.items():
        key = str(raw_key).strip()
        if key not in _EXECUTION_MANIFEST_ALLOWED_KEYS:
            continue
        if any(marker in key.casefold() for marker in _EXECUTION_MANIFEST_SECRET_MARKERS):
            continue
        if key == "permission_controls_enabled":
            if type(raw_item) is not bool:
                return None
            # Only server-owned minting or an integrity-checked stored Run may
            # provide this field. A caller's manifest is never authority.
            continue
        if key == "route_snapshot":
            from .agent_model_routing import safe_route_snapshot

            snapshot = safe_route_snapshot(raw_item)
            if not snapshot:
                return None
            clean[key] = snapshot
            continue
        if isinstance(raw_item, (str, int, bool)) or raw_item is None:
            text_value = str(raw_item) if isinstance(raw_item, str) else raw_item
            if isinstance(text_value, str) and (
                len(text_value) > 512
                or "/" in text_value
                or "\\" in text_value
            ):
                return None
            if key in {"workspace_access", "network_access"} and isinstance(text_value, str):
                allowed_values = (
                    {"none", "read", "write"}
                    if key == "workspace_access"
                    else {"none", "organization", "allowlist", "broad"}
                )
                if text_value.casefold() not in allowed_values:
                    return None
            if key in {"run_scope_hash", "authority_hash"} and isinstance(text_value, str):
                if not re.fullmatch(r"[0-9a-f]{64}", text_value.casefold()):
                    return None
            if key in {"agent_id", "agent_revision_id", "project_id", "task_id", "persona_id"} and isinstance(text_value, str):
                if parse_uuid(text_value) is None:
                    return None
            clean[key] = text_value
            continue
        if isinstance(raw_item, (list, tuple)):
            if len(raw_item) > 128 or any(not isinstance(item, (str, int, bool)) for item in raw_item):
                return None
            values = []
            for item in raw_item:
                if isinstance(item, str):
                    if (
                        len(item) > 160
                        or "/" in item
                        or "\\" in item
                        or any(marker in item.casefold() for marker in _EXECUTION_MANIFEST_SECRET_MARKERS)
                    ):
                        return None
                    if key == "capabilities" and item not in AGENT_CAPABILITY_CATALOG:
                        return None
                values.append(item)
            clean[key] = list(dict.fromkeys(values))
            continue
        return None
    if not clean:
        return None
    return clean


def _sanitize_context_manifest_fields(value: Any) -> Any:
    """Strip full Manifest bodies from result/event metadata."""

    if isinstance(value, list):
        return [_sanitize_context_manifest_fields(item) for item in value]
    if not isinstance(value, dict):
        return value
    clean = {
        str(key): _sanitize_context_manifest_fields(item)
        for key, item in value.items()
        if key != "context_manifest"
    }
    if "context_manifest" in value:
        ref = _validated_context_manifest_ref(value.get("context_manifest"))
        if ref is not None:
            clean["context_manifest"] = ref
        else:
            clean.pop("context_manifest", None)
    return clean


def conversation_dispatch_fingerprint(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(
        _jsonable(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _redact_sensitive_tool_data(
    value: Any,
    *,
    tool_name: str | None = None,
) -> Any:
    """Remove transient private tool output before durable AgentRun storage."""

    if isinstance(value, list):
        return [
            _redact_sensitive_tool_data(item, tool_name=tool_name)
            for item in value
        ]
    if not isinstance(value, dict):
        return value

    operations_tool_name = (
        _clean_tool_name(tool_name)
        if _is_operations_tool_name(tool_name)
        else _operations_tool_name_from_mapping(value)
    )
    if operations_tool_name:
        # Apply generic credential redaction first so labelled/Bearer secrets
        # in ordinary Operations fields cannot survive, then apply the
        # field-aware projection last to retain its explicit marker and safe
        # IDs/hashes/statuses.
        safe_value, safe_ok = _safe_audit_redact(value)
        if not safe_ok or not isinstance(safe_value, dict):
            return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}
        redacted = _redact_operations_value(
            safe_value,
            tool_name=operations_tool_name,
        )
    else:
        # Generic cloud and stream payloads are also an audit boundary.
        # Previously only Operations payloads went through the shared display
        # redactor, allowing arbitrary provider
        # metadata to retain labelled/Bearer credentials verbatim.  Apply the
        # same fail-closed projection to every mapping while leaving ordinary
        # non-secret text untouched.
        safe_value, safe_ok = _safe_audit_redact(value)
        if not safe_ok or not isinstance(safe_value, dict):
            return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}
        redacted = safe_value
    # A transport payload can contain more than one tool call alongside a
    # nested tool_result.  Project each child independently so one tool's
    # sensitivity does not hide or expose another tool's result.
    def associated_tool_name(item: dict[str, Any]) -> str:
        name = _clean_tool_name(item.get("tool") or item.get("tool_name"))
        if name:
            return name
        # Provider-native records may put the tool name in the call/function
        # object while storing that call's result on the surrounding record.
        for key in ("call", "function", "tool_call"):
            child = item.get(key)
            if isinstance(child, dict):
                name = associated_tool_name(child)
                if name:
                    return name
        return _clean_tool_name(item.get("name"))

    def contains_projected_tool(item: Any) -> bool:
        if isinstance(item, list):
            return any(contains_projected_tool(child) for child in item)
        if not isinstance(item, dict):
            return False
        name = associated_tool_name(item)
        return name in SENSITIVE_TOOL_RESULT_NAMES or _is_operations_tool_name(name) or any(
            contains_projected_tool(child) for child in item.values()
            if isinstance(child, (dict, list))
        )

    redacted = {
        key: _redact_sensitive_tool_data(item)
        if contains_projected_tool(item) else item
        for key, item in redacted.items()
    }
    tool_result = redacted.get("tool_result")
    tool_name = _clean_tool_name(tool_name) or associated_tool_name(redacted)
    if not tool_name and isinstance(tool_result, dict):
        tool_name = _clean_tool_name(
            tool_result.get("tool")
            or tool_result.get("tool_name")
            or tool_result.get("name")
        )
    if tool_name not in SENSITIVE_TOOL_RESULT_NAMES:
        return redacted

    for key in ("output", "result", "stderr"):
        if key in redacted:
            redacted[key] = SENSITIVE_TOOL_RESULT_MARKER
    if isinstance(tool_result, dict):
        for key in ("output", "result", "stderr"):
            if key in tool_result:
                tool_result[key] = SENSITIVE_TOOL_RESULT_MARKER
    return redacted


def _safe_audit_redact(value: Any) -> tuple[Any, bool]:
    """Secret-redact an audit value, failing closed on redactor errors."""

    try:
        from .outbound_privacy_service import redact_secret_for_local_display

        value_for_redaction = value
        json_string = False
        if isinstance(value, str):
            candidate = value.strip()
            if candidate.startswith(("{", "[")):
                try:
                    value_for_redaction = json.loads(candidate)
                    json_string = isinstance(value_for_redaction, (dict, list))
                except (TypeError, ValueError):
                    value_for_redaction = value
        redacted = redact_secret_for_local_display(value_for_redaction)
        redacted = _redact_nested_json_strings(
            redacted,
            redact_secret_for_local_display,
        )
        # Force a strict JSON boundary here: provider SDK objects and
        # unserializable values must never fall back to their raw repr in
        # durable audit.
        _strict_audit_jsonable(redacted)
        if json_string and redacted == value_for_redaction:
            return value, True  # Nothing was masked, so the text keeps the form it was written in.
        if json_string:
            redacted = json.dumps(
                _strict_audit_jsonable(redacted),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        return redacted, True
    except Exception:
        return AUDIT_REDACTION_FAILED_MARKER, False


def _is_cloud_advisor_content_key(value: Any) -> bool:
    normalized, compact = _normalized_security_key(value)
    return (
        normalized in _CLOUD_ADVISOR_CONTENT_KEYS
        or compact in _CLOUD_ADVISOR_CONTENT_KEYS_COMPACT
    )


def _project_cloud_advisor_audit_value(value: Any) -> tuple[Any, bool]:
    """Project one Cloud Advisor value to metadata without retaining bodies.

    Cloud Advisor's ``advisory_text`` is returned to the live parent, not to
    durable AgentRun/audit storage.  This projection recursively removes
    prompt/reply/payload-like fields while retaining the surrounding outcome,
    routing, budget and usage metadata.  It is intentionally independent of
    the privacy gateway: the gateway protects bytes before transport, whereas
    this function protects the local durable audit boundary.
    """

    if isinstance(value, list):
        projected: list[Any] = []
        dropped = False
        for item in value:
            clean, item_dropped = _project_cloud_advisor_audit_value(item)
            projected.append(clean)
            dropped = dropped or item_dropped
        return projected, dropped
    if isinstance(value, tuple):
        projected_items, dropped = _project_cloud_advisor_audit_value(list(value))
        return projected_items, dropped
    if not isinstance(value, dict):
        return value, False

    projected_dict: dict[str, Any] = {}
    dropped = False
    for key, item in value.items():
        key_text = str(key)
        if _is_cloud_advisor_content_key(key_text):
            dropped = True
            continue
        clean, item_dropped = _project_cloud_advisor_audit_value(item)
        projected_dict[key_text] = clean
        dropped = dropped or item_dropped
    return projected_dict, dropped


def sanitize_cloud_advisor_audit_value(value: Any) -> dict[str, Any]:
    """Return a metadata-only projection for Cloud Advisor persistence.

    The helper is public so callers that create an audit record directly can
    apply the same contract as :class:`AgentRunService`.  Redaction failures
    fail closed and never fall back to ``repr(value)``.
    """

    # Tool results/transcripts often arrive as the JSON string emitted by the
    # runtime registry.  Decode only an object-shaped envelope so status and
    # route metadata remain useful; arbitrary text is withheld wholesale.
    candidate = value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            decoded = None
        candidate = decoded if isinstance(decoded, dict) else {}
    safe_value, ok = _safe_audit_redact(candidate)
    if not ok or not isinstance(safe_value, dict):
        return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}
    projected, dropped = _project_cloud_advisor_audit_value(safe_value)
    if not isinstance(projected, dict):
        return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}
    if dropped:
        projected["content_redacted"] = True
    try:
        return _strict_audit_jsonable(projected)
    except Exception:
        return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}


def _safe_audit_metadata(value: Any) -> dict[str, Any]:
    """Normalize metadata before writing it to a durable run/edge row."""

    safe = _redact_sensitive_tool_data(value if isinstance(value, dict) else {})
    if not isinstance(safe, dict):
        return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}
    safe = _sanitize_context_manifest_fields(safe)
    try:
        return _strict_audit_jsonable(safe)
    except Exception:
        return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}


def _sanitize_serialized_agent_run(value: Any) -> dict[str, Any]:
    """Apply the durable audit contract at the API/read projection too.

    Older rows may predate the write-side sanitizer, and tests/tools can build
    ORM rows directly.  Never return those values verbatim from ``get_run`` or
    ``list_runs``; re-project result, metadata, events and tool evidence on
    read as a final defence.
    """

    payload = dict(value) if isinstance(value, dict) else {}
    payload["metadata"] = _safe_audit_metadata(
        payload.get("metadata"),
    )
    result = _sanitize_context_manifest_fields(
        _redact_sensitive_tool_data(payload.get("result") or {})
    )
    if isinstance(result, dict) and "assistant_response" in result:
        result["assistant_response"] = sanitize_assistant_display_text(
            result.get("assistant_response")
        )
    payload["result"] = result
    if payload.get("error") is not None:
        payload["error"] = sanitize_durable_error_text(payload["error"])

    events = payload.get("events")
    if isinstance(events, list):
        clean_events: list[dict[str, Any]] = []
        for event in events:
            if not isinstance(event, dict):
                continue
            clean_event = dict(event)
            clean_event["payload"] = _redact_sensitive_tool_data(
                clean_event.get("payload") or {}
            )
            event_tool_name = _clean_tool_name(
                clean_event["payload"].get("tool_name")
                if isinstance(clean_event["payload"], dict)
                else None
            )
            if (
                event_tool_name.casefold() == CLOUD_ADVISOR_TOOL_NAME
            ):
                clean_event["payload"] = sanitize_cloud_advisor_audit_value(
                    clean_event["payload"]
                )
                clean_event["message"] = CLOUD_ADVISOR_CONTENT_REDACTED_MARKER
            elif clean_event.get("message") is not None:
                clean_event["message"] = sanitize_durable_error_text(
                    clean_event["message"]
                )
            clean_events.append(clean_event)
        payload["events"] = clean_events

    tool_calls = payload.get("tool_calls")
    if isinstance(tool_calls, list):
        clean_tool_calls: list[dict[str, Any]] = []
        for item in tool_calls:
            if not isinstance(item, dict):
                continue
            clean_item = dict(item)
            item_tool_name = _clean_tool_name(
                clean_item.get("tool_name")
                or clean_item.get("name")
                or clean_item.get("tool")
            )
            if item_tool_name.casefold() == CLOUD_ADVISOR_TOOL_NAME:
                clean_item["arguments"] = sanitize_cloud_advisor_audit_value(
                    clean_item.get("arguments") or {}
                )
                clean_item["result"] = sanitize_cloud_advisor_audit_value(
                    clean_item.get("result") or {}
                )
                clean_item["metadata"] = sanitize_cloud_advisor_audit_value(
                    clean_item.get("metadata") or {}
                )
            else:
                clean_item["arguments"] = _safe_audit_arguments(
                    clean_item.get("arguments") or {}
                )
                if clean_item.get("result") is not None:
                    clean_item["result"] = _safe_audit_result(
                        clean_item.get("result")
                    )
                clean_item["metadata"] = _safe_audit_metadata(
                    clean_item.get("metadata")
                )
            clean_tool_calls.append(clean_item)
        payload["tool_calls"] = clean_tool_calls

    return payload


def _redact_nested_json_strings(value: Any, redactor) -> Any:
    """Apply secret redaction inside JSON-encoded argument/result strings."""

    if isinstance(value, dict):
        return {
            key: _redact_nested_json_strings(item, redactor)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_nested_json_strings(item, redactor) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_nested_json_strings(item, redactor) for item in value)
    if not isinstance(value, str):
        return value
    candidate = value.strip()
    if not candidate.startswith(("{", "[")):
        return value
    try:
        parsed = json.loads(candidate)
    except (TypeError, ValueError):
        return value
    if not isinstance(parsed, (dict, list)):
        return value
    redacted = redactor(parsed)
    redacted = _redact_nested_json_strings(redacted, redactor)
    return json.dumps(
        _strict_audit_jsonable(redacted),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _strict_audit_jsonable(value: Any) -> Any:
    """Convert only known scalar/container values; reject opaque objects."""

    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and not (value == value and abs(value) != float("inf")):
            raise ValueError("non-finite audit value")
        return value
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _strict_audit_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strict_audit_jsonable(item) for item in value]
    raise TypeError(f"unsupported audit value: {type(value).__name__}")


def _safe_audit_correlation(value: Any) -> str | None:
    """Keep a useful correlation id without preserving token-shaped text."""

    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > 160 or any(ord(char) < 32 for char in text):
        return "sha256:" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    redacted, ok = _safe_audit_redact(text)
    if not ok:
        # Keep ordinary operation ids useful even when the optional redactor
        # is unavailable; hash only token-shaped identifiers in this fallback.
        if re.search(
            r"(?i)(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|secret|password|bearer\s+|(?:sk|AIza)[-_A-Za-z0-9]{8,})",
            text,
        ):
            return "sha256:" + hashlib.sha256(
                text.encode("utf-8", "replace")
            ).hexdigest()
        return text
    if not isinstance(redacted, str) or redacted != text:
        return "sha256:" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    return text


def _safe_audit_arguments(value: Any) -> dict[str, Any]:
    """Return a JSON object suitable for ``AgentRunToolCall.arguments``."""

    redacted, ok = _safe_audit_redact(value if isinstance(value, dict) else {})
    if ok and isinstance(redacted, dict):
        try:
            return _strict_audit_jsonable(redacted)
        except Exception:
            pass
    return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}


def _safe_audit_result(value: Any) -> str:
    """Return a bounded, secret-redacted text result for durable audit."""

    redacted, ok = _safe_audit_redact(value)
    if not ok:
        return AUDIT_REDACTION_FAILED_MARKER
    if isinstance(redacted, (dict, list, tuple)):
        try:
            return _clip(
                json.dumps(
                    _strict_audit_jsonable(redacted),
                    ensure_ascii=False,
                    sort_keys=True,
                )
            ) or ""
        except Exception:
            return AUDIT_REDACTION_FAILED_MARKER
    return _clip(redacted) or ""


def sanitize_tool_audit_payload(value: Any) -> dict[str, Any]:
    """Redact tool stream payloads while retaining safe correlation/status.

    The stream event is an audit projection, not an authority channel.  Tool
    names, call/operation identifiers, and status booleans remain available for
    timeline correlation; arguments/results are secret-redacted and become an
    explicit marker if redaction cannot be completed safely.
    """

    if not isinstance(value, dict):
        return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}
    redacted, ok = _safe_audit_redact(value)
    if not ok or not isinstance(redacted, dict):
        # Preserve only bounded correlation/status fields from the raw payload.
        marker: dict[str, Any] = {
            "_redacted": AUDIT_REDACTION_FAILED_MARKER,
        }
        for key in _TOOL_AUDIT_CORRELATION_KEYS:
            if key in value and key != "id":
                marker[key] = (
                    _safe_audit_correlation(value[key])
                    if key in _TOOL_AUDIT_ID_KEYS
                    else value[key]
                )
        for key in ("tool", "tool_name", "name", "id"):
            if key in value:
                marker[key] = (
                    _safe_audit_correlation(value[key])
                    if key in _TOOL_AUDIT_ID_KEYS
                    else value[key]
                )
        for key in _TOOL_AUDIT_ARGUMENT_KEYS | _TOOL_AUDIT_RESULT_KEYS:
            if key in value:
                marker[key] = AUDIT_REDACTION_FAILED_MARKER
        nested_result = value.get("tool_result")
        if isinstance(nested_result, dict):
            nested_marker: dict[str, Any] = {
                "_redacted": AUDIT_REDACTION_FAILED_MARKER,
            }
            for key in _TOOL_AUDIT_CORRELATION_KEYS:
                if key in nested_result:
                    nested_marker[key] = (
                        _safe_audit_correlation(nested_result[key])
                        if key in _TOOL_AUDIT_ID_KEYS
                        else nested_result[key]
                    )
            for key in ("tool", "tool_name", "name", "id"):
                if key in nested_result:
                    nested_marker[key] = (
                        _safe_audit_correlation(nested_result[key])
                        if key in _TOOL_AUDIT_ID_KEYS
                        else nested_result[key]
                    )
            marker["tool_result"] = nested_marker
        return marker

    payload = _strict_audit_jsonable(redacted)
    # Keep correlation and status exactly as emitted; secret redaction only
    # applies to argument/result-bearing fields.
    for key in _TOOL_AUDIT_CORRELATION_KEYS:
        if key in value:
            payload[key] = (
                _safe_audit_correlation(value[key])
                if key in _TOOL_AUDIT_ID_KEYS
                else value[key]
            )
    for key in _TOOL_AUDIT_ARGUMENT_KEYS | _TOOL_AUDIT_RESULT_KEYS:
        if key not in value:
            continue
        raw = value[key]
        if key in _TOOL_AUDIT_ARGUMENT_KEYS:
            safe = _safe_audit_arguments(raw)
            payload[key] = safe if isinstance(raw, dict) else safe
        elif key == "tool_result" and isinstance(raw, dict):
            nested = sanitize_tool_audit_payload(raw)
            payload[key] = nested
        else:
            safe_result, result_ok = _safe_audit_redact(raw)
            payload[key] = safe_result if result_ok else AUDIT_REDACTION_FAILED_MARKER
    return payload


_STREAM_DISPLAY_TEXT_KEYS = frozenset(
    {"text", "content", "delta", "message", "output", "error"}
)


def sanitize_assistant_display_text(value: Any) -> str:
    """Return a secret-redacted assistant string for persistence/UI display."""

    if value is None:
        return ""
    if not isinstance(value, str):
        return AUDIT_REDACTION_FAILED_MARKER
    redacted, ok = _safe_audit_redact(value)
    if not ok or not isinstance(redacted, str):
        return AUDIT_REDACTION_FAILED_MARKER
    # Assistant content is persisted as a full conversation turn.  Stream
    # event payloads apply their own bounded projection; this helper must not
    # truncate long replies after redacting a token near the suffix.
    return redacted


def sanitize_durable_error_text(value: Any) -> str:
    """Return a secret-redacted error suitable for durable AgentRun fields."""

    if value is None:
        return ""
    if not isinstance(value, str):
        return AUDIT_REDACTION_FAILED_MARKER
    redacted, ok = _safe_audit_redact(value)
    if not ok or not isinstance(redacted, str):
        return AUDIT_REDACTION_FAILED_MARKER
    return _clip(redacted, max_chars=5000) or ""


def sanitize_stream_display_payload(
    event_type: str,
    value: Any,
) -> dict[str, Any]:
    """Build one safe stream projection for both audit and websocket paths."""

    normalized_type = str(event_type or "").strip().lower()
    if normalized_type.startswith("stream."):
        normalized_type = normalized_type.split(".", 1)[1]
    if normalized_type in {"tool_start", "tool_end"}:
        return sanitize_tool_audit_payload(value)
    if not isinstance(value, dict):
        return {"_redacted": AUDIT_REDACTION_FAILED_MARKER}

    redacted, ok = _safe_audit_redact(value)
    if not ok or not isinstance(redacted, dict):
        # Reuse the tool sanitizer's fail-closed correlation projection for
        # non-tool progress events, then attach only display markers.
        marker = sanitize_tool_audit_payload(value)
        for key in _STREAM_DISPLAY_TEXT_KEYS:
            if key in value:
                marker[key] = AUDIT_REDACTION_FAILED_MARKER
        return marker
    payload = _strict_audit_jsonable(redacted)
    for key in _TOOL_AUDIT_CORRELATION_KEYS:
        if key in value:
            payload[key] = (
                _safe_audit_correlation(value[key])
                if key in _TOOL_AUDIT_ID_KEYS
                else value[key]
            )
    for key in _STREAM_DISPLAY_TEXT_KEYS:
        if key in value:
            payload[key] = sanitize_assistant_display_text(value[key])
            # Preserve the established event-size bound.  The final
            # persistence/UI path uses sanitize_assistant_display_text
            # directly and therefore remains untruncated.
            if normalized_type != "stream_token":
                text_value = payload[key]
                if isinstance(text_value, str) and len(text_value) > 4000:
                    payload[key] = text_value[:4000].rstrip() + "\n... (truncated)"
    return payload


def _durable_tool_result(tool_name: str, result: Any) -> Any:
    if _clean_tool_name(tool_name) in SENSITIVE_TOOL_RESULT_NAMES:
        return SENSITIVE_TOOL_RESULT_MARKER
    if _clean_tool_name(tool_name).casefold() == CLOUD_ADVISOR_TOOL_NAME:
        # Advisory text is an in-memory parent result; durable tool-call rows
        # keep only status/routing metadata.
        return sanitize_cloud_advisor_audit_value(result)
    if _is_operations_tool_name(tool_name):
        if isinstance(result, (dict, list, str)):
            return _redact_operations_json_arguments(
                result,
                tool_name=_clean_tool_name(tool_name),
            )
    return result


def redact_sensitive_model_transcript(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Redact transient tool bodies from provider transcripts before persistence.

    Provider adapters do not all use the same function-call shape.  Handle
    OpenAI-style ``tool_calls``, legacy ``function_call`` messages, and tool
    result messages while preserving non-sensitive IDs/hashes/status fields.
    """

    tool_names_by_call_id: dict[str, str] = {}
    redacted_messages: list[dict[str, Any]] = []
    for message in messages:
        next_message = dict(message)
        tool_calls = next_message.get("tool_calls")
        if isinstance(tool_calls, list):
            redacted_calls: list[Any] = []
            for call in tool_calls:
                if not isinstance(call, dict):
                    redacted_calls.append(call)
                    continue
                redacted_call = dict(call)
                function = call.get("function")
                function_name = (
                    function.get("name")
                    if isinstance(function, dict)
                    else None
                )
                call_id = str(call.get("id") or call.get("tool_call_id") or "")
                tool_name = _clean_tool_name(
                    function_name or call.get("name") or call.get("tool")
                )
                if call_id and tool_name:
                    tool_names_by_call_id[call_id] = tool_name
                if tool_name.casefold() == CLOUD_ADVISOR_TOOL_NAME:
                    if isinstance(function, dict) and "arguments" in function:
                        redacted_function = dict(function)
                        redacted_function["arguments"] = json.dumps(
                            sanitize_cloud_advisor_audit_value(
                                function.get("arguments")
                            ),
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                        redacted_call["function"] = redacted_function
                    elif "arguments" in redacted_call:
                        redacted_call["arguments"] = sanitize_cloud_advisor_audit_value(
                            redacted_call.get("arguments")
                        )
                elif _is_operations_tool_name(tool_name):
                    if isinstance(function, dict):
                        redacted_function = dict(function)
                        if "arguments" in redacted_function:
                            redacted_function["arguments"] = _redact_operations_json_arguments(
                                redacted_function["arguments"],
                                tool_name=tool_name,
                            )
                        redacted_call["function"] = redacted_function
                    elif "arguments" in redacted_call:
                        redacted_call["arguments"] = _redact_operations_json_arguments(
                            redacted_call["arguments"],
                            tool_name=tool_name,
                        )
                redacted_calls.append(redacted_call)
            next_message["tool_calls"] = redacted_calls

        # Legacy OpenAI function-call shape: {function_call: {name,
        # arguments}}.  It has no call id, so the function name is authoritative.
        function_call = next_message.get("function_call")
        if isinstance(function_call, dict):
            function_name = _clean_tool_name(
                function_call.get("name")
                or function_call.get("tool")
            )
            if _is_operations_tool_name(function_name) and "arguments" in function_call:
                redacted_function_call = dict(function_call)
                redacted_function_call["arguments"] = _redact_operations_json_arguments(
                    redacted_function_call["arguments"],
                    tool_name=function_name,
                )
                next_message["function_call"] = redacted_function_call

        if next_message.get("role") == "tool":
            call_id = str(next_message.get("tool_call_id") or "")
            tool_name = _clean_tool_name(
                next_message.get("name")
                or next_message.get("tool")
                or tool_names_by_call_id.get(call_id)
            )
            if tool_name in SENSITIVE_TOOL_RESULT_NAMES:
                next_message["content"] = SENSITIVE_TOOL_RESULT_MARKER
                for key in ("output", "result"):
                    if key in next_message:
                        next_message[key] = SENSITIVE_TOOL_RESULT_MARKER
            elif tool_name.casefold() == CLOUD_ADVISOR_TOOL_NAME:
                projected = sanitize_cloud_advisor_audit_value(
                    next_message.get("content")
                )
                next_message["content"] = json.dumps(
                    projected,
                    ensure_ascii=False,
                    sort_keys=True,
                )
                for key in ("output", "result"):
                    if key in next_message:
                        next_message[key] = projected
            elif _is_operations_tool_name(tool_name):
                # Tool results are often JSON strings in ``content`` but some
                # providers preserve the decoded object under ``result`` or
                # ``output``.  Apply the same field-aware redaction to each.
                if "content" in next_message:
                    next_message["content"] = _redact_operations_json_arguments(
                        next_message["content"],
                        tool_name=tool_name,
                    )
                for key in ("output", "result", "arguments", "args"):
                    if key in next_message:
                        next_message[key] = _redact_operations_json_arguments(
                            next_message[key],
                            tool_name=tool_name,
                        )
        elif next_message.get("role") == "function":
            tool_name = _clean_tool_name(next_message.get("name"))
            if tool_name.casefold() == CLOUD_ADVISOR_TOOL_NAME:
                next_message["content"] = json.dumps(
                    sanitize_cloud_advisor_audit_value(next_message.get("content")),
                    ensure_ascii=False,
                    sort_keys=True,
                )
            elif _is_operations_tool_name(tool_name):
                for key in ("content", "output", "result", "arguments", "args"):
                    if key in next_message:
                        next_message[key] = _redact_operations_json_arguments(
                            next_message[key],
                            tool_name=tool_name,
                        )
        redacted_messages.append(next_message)
    return redacted_messages


def redact_sensitive_chat_metadata(
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Apply transcript redaction at the final conversation persistence boundary."""

    redacted = dict(metadata)
    transcript = redacted.get("model_transcript")
    if isinstance(transcript, list):
        redacted["model_transcript"] = redact_sensitive_model_transcript(
            [
                dict(message)
                for message in transcript
                if isinstance(message, dict)
            ]
        )
    return redacted


def _clip(text: Any, max_chars: int = 20000) -> str | None:
    if text is None:
        return None
    value = str(text)
    if len(value) <= max_chars:
        return value
    return value[:max_chars].rstrip() + "\n... (truncated)"


def _canonical_tool_arguments(value: Any) -> str:
    """Return a stable representation for approved-action argument matching."""

    return json.dumps(
        _jsonable(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def canonical_audit_digest(value: Any) -> str:
    """Hash canonical raw tool data without retaining the raw value."""

    return "sha256:" + hashlib.sha256(
        _canonical_tool_arguments(value).encode("utf-8")
    ).hexdigest()


def _is_audit_digest(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return len(text) == 71 and text.startswith("sha256:") and all(
        character in "0123456789abcdef" for character in text[7:]
    )


def fold_cancelled_chat_snapshot(
    events: list[AgentRunEvent],
) -> dict[str, Any]:
    """Fold the latest streamed attempt into a durable cancelled-turn snapshot."""

    content_parts: list[str] = []
    tool_results: list[dict[str, Any]] = []
    tool_result_keys: set[str] = set()
    stream_start_sequence: int | None = None
    last_stream_token_sequence: int | None = None

    for event in sorted(events, key=lambda item: int(item.sequence or 0)):
        payload = event.payload if isinstance(event.payload, dict) else {}
        if event.event_type == "stream.stream_start":
            content_parts = []
            tool_results = []
            tool_result_keys = set()
            stream_start_sequence = int(event.sequence or 0)
            last_stream_token_sequence = None
            continue
        if event.event_type == "stream.assistant_text":
            # Native tool-call rounds publish their visible intermediate text
            # through assistant_text.  It is intentionally separate from the
            # final stream_token path, but it still belongs in a cancelled
            # turn's latest partial draft.
            content = payload.get("text")
            if not isinstance(content, str) or not content:
                content = payload.get("content")
            if isinstance(content, str) and content:
                content_parts.append(content)
            continue
        if event.event_type == "stream.stream_token":
            content = payload.get("content")
            if isinstance(content, str) and content:
                content_parts.append(content)
                last_stream_token_sequence = int(event.sequence or 0)
            continue
        if event.event_type == "stream.stream_end":
            content = payload.get("content")
            if isinstance(content, str) and content:
                content_parts = [content]
            continue
        if event.event_type != "stream.tool_end":
            continue
        tool_result = payload.get("tool_result")
        if isinstance(tool_result, dict):
            correlations = {
                str(source.get(field) or "").strip()
                for source in (payload, tool_result)
                for field in ("operation_id", "tool_call_id", "call_id")
                if str(source.get(field) or "").strip()
            }
            if correlations and any(
                f"id:{correlation}" in tool_result_keys
                for correlation in correlations
            ):
                continue
            tool_result_keys.update(
                f"id:{correlation}" for correlation in correlations
            )
            tool_results.append(
                {
                    str(key): _jsonable(value)
                    for key, value in tool_result.items()
                    if key != "tool_call_id"
                }
            )

    return {
        "content": "".join(content_parts),
        "tool_results": tool_results,
        "stream_start_sequence": stream_start_sequence,
        "last_stream_token_sequence": last_stream_token_sequence,
    }


def _dt(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _clean_tool_name(value: Any) -> str:
    return str(value or "").strip()


def _looks_like_shell_command(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    lower = text.lower()
    shell_markers = (
        "powershell.exe",
        "\\pwsh.exe",
        "/pwsh",
        "cmd.exe",
        " -command ",
        " -command'",
        " -command\"",
        " /c ",
        " -c ",
    )
    return any(marker in lower for marker in shell_markers)


def _normalize_tool_name(value: Any) -> str:
    clean_name = _clean_tool_name(value)
    if _looks_like_shell_command(clean_name):
        return "shell_command"
    return clean_name


def _payload_shell_command(payload: dict[str, Any]) -> str:
    tool_args = payload.get("tool_args")
    if isinstance(tool_args, dict):
        command = tool_args.get("command")
        if isinstance(command, str) and _looks_like_shell_command(command):
            return command.strip()

    tool_result = payload.get("tool_result")
    if isinstance(tool_result, dict):
        arguments = tool_result.get("arguments")
        if isinstance(arguments, dict):
            command = arguments.get("command")
            if isinstance(command, str) and _looks_like_shell_command(command):
                return command.strip()
    return ""


def _payload_text(payload: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _model_text(payload: dict[str, Any], *keys: str) -> str:
    value = _payload_text(payload, *keys)
    if value.strip().lower() == "default":
        return ""
    return value


def _humanize_key(value: str) -> str:
    return value.replace("_", " ").strip() or "ツール"


TOOL_OPERATION_LABELS = {
    "web_search": "Webを検索",
    "search_web": "Webを検索",
    "web_fetch": "Webページを取得",
    "web_map": "サイト内URLを探索",
    "web_crawl": "サイトをクロール",
    "web_follow_links": "関連リンクを追跡",
    "shell_command": "コマンドを実行",
    "get_weather": "天気を確認",
    "get_current_time": "現在時刻を確認",
    "calculate": "計算を実行",
    "create_task": "タスクを作成",
    "update_task": "タスクを更新",
    "list_tasks": "タスクを確認",
    "list_project_information": "案件情報を確認",
    "get_project_context": "案件コンテキストを確認",
    "list_record_tables": "台帳を確認",
    "read_file": "ファイルを読み取り",
    "write_file": "ファイルを編集",
    "execute_code": "コードを実行",
    "generate_image": "画像を生成",
    "run_budget_usage_unavailable": "利用量を確認できませんでした",
    "run_budget_exceeded": "実行の上限に達しました",
}

# Framework-owned budget receipts are audit records, not tools the user ran.
# The timeline shows a plain sentence for them; the structured failure stays in
# the durable ToolCall / run result for the audit sheet.
BUDGET_RECEIPT_TIMELINE_SUMMARIES = {
    "run_budget_usage_unavailable": (
        "この実行の利用量を確認できなかったため、上限内に収まったかを判定できませんでした。"
    ),
    "run_budget_exceeded": "この実行のトークン数またはツール呼び出し数が上限に達しました。",
}


def _tool_operation_label(tool_name: str, actor_label: str | None = None) -> str:
    return TOOL_OPERATION_LABELS.get(
        tool_name,
        f"{actor_label or _humanize_key(tool_name)}を実行",
    )


def _event_operation_key(event: AgentRunEvent) -> str:
    payload = event.payload if isinstance(event.payload, dict) else {}
    return canonical_event_operation_key(payload)


def _event_tool_arguments(payload: dict[str, Any]) -> dict[str, Any]:
    tool_name = _event_tool_name("", payload)
    for key in ("tool_args", "arguments", "args"):
        value = payload.get(key)
        if isinstance(value, dict):
            normalized = _jsonable(value)
            if _is_operations_tool_name(tool_name):
                return _redact_operations_value(
                    normalized,
                    tool_name=tool_name,
                )
            return normalized
    tool_result = payload.get("tool_result")
    if isinstance(tool_result, dict):
        for key in ("arguments", "args"):
            value = tool_result.get(key)
            if isinstance(value, dict):
                normalized = _jsonable(value)
                if _is_operations_tool_name(tool_name):
                    return _redact_operations_value(
                        normalized,
                        tool_name=tool_name,
                    )
                return normalized
    return {}


def _event_tool_result(payload: dict[str, Any]) -> str | None:
    tool_result = payload.get("tool_result")
    if not isinstance(tool_result, dict):
        return None
    for key in ("output", "result"):
        value = tool_result.get(key)
        if value is not None:
            tool_name = _event_tool_name("", payload)
            if _is_operations_tool_name(tool_name):
                value = _durable_tool_result(tool_name, value)
            return _clip(value)
    return None


_TOOL_SUCCESS_STATUSES = frozenset(
    {"success", "succeeded", "complete", "completed", "done", "ok"}
)
_TOOL_FAILURE_STATUSES = frozenset(
    {"failed", "failure", "error", "errored", "cancelled", "canceled", "aborted"}
)


def _tool_status_value(value: Any) -> bool | None:
    """Normalize the status variants emitted by provider/tool adapters."""

    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 0:
            return False
        if value == 1:
            return True
    normalized = str(value or "").strip().lower()
    if normalized in _TOOL_SUCCESS_STATUSES or normalized in {"true", "yes", "1"}:
        return True
    if normalized in _TOOL_FAILURE_STATUSES or normalized in {"false", "no", "0"}:
        return False
    return None


def _tool_payload_outcome(
    payload: dict[str, Any] | None,
    *,
    event_status: Any = None,
    completed: bool = False,
) -> tuple[bool | None, str | None, str | None, bool]:
    """Return ``(success, error, result, explicit)`` for one tool payload.

    ``explicit`` distinguishes a provider's status/error from the historical
    shape where a ``stream.tool_end`` merely meant "the operation ended".
    This lets a durable ToolCall remain authoritative when old end events have
    no success field, while still honoring a concrete tool error/status.
    """

    source = payload if isinstance(payload, dict) else {}
    tool_result = source.get("tool_result")
    result_payload = tool_result if isinstance(tool_result, dict) else source
    result = None
    for key in ("output", "result"):
        value = result_payload.get(key)
        if value is not None:
            result = _clip(value)
            break

    error = _event_tool_error(source)
    if error:
        return False, error, result, True

    status_values: list[Any] = [event_status, source.get("status"), source.get("state")]
    for candidate in (tool_result,):
        if isinstance(candidate, dict):
            status_values.extend([candidate.get("status"), candidate.get("state")])
    for value in status_values:
        status = _tool_status_value(value)
        if status is not None:
            return status, None, result, True

    bool_values: list[Any] = []
    for candidate in (source, tool_result):
        if not isinstance(candidate, dict):
            continue
        bool_values.extend(
            candidate.get(key)
            for key in ("success", "successful", "ok", "succeeded")
            if key in candidate
        )
    for value in bool_values:
        status = _tool_status_value(value)
        if status is not None:
            return status, None, result, True

    # A non-zero process/HTTP exit code is a tool failure even when the
    # adapter omitted the separate ``error`` field.
    for candidate in (source, tool_result):
        if not isinstance(candidate, dict):
            continue
        for key in ("exit_code", "returncode", "exit_status"):
            if key not in candidate or candidate[key] is None:
                continue
            try:
                code = int(candidate[key])
            except (TypeError, ValueError):
                continue
            return (code == 0), None, result, True

    if completed:
        # Legacy ``stream.tool_end`` records had no status but did indicate a
        # completed invocation.  Preserve that successful-history behavior.
        return True, None, result, False
    return None, None, result, False


def _event_tool_error(payload: dict[str, Any]) -> str | None:
    tool_result = payload.get("tool_result")
    if isinstance(tool_result, dict) and tool_result.get("error"):
        return _clip(tool_result["error"], max_chars=4000)
    if payload.get("error"):
        return _clip(payload["error"], max_chars=4000)
    return None


def _event_tool_name(event_type: str, payload: dict[str, Any]) -> str:
    tool_name = _clean_tool_name(
        payload.get("tool")
        or payload.get("tool_name")
        or payload.get("name")
    )
    if tool_name:
        return tool_name

    tool_result = payload.get("tool_result")
    if isinstance(tool_result, dict):
        return _clean_tool_name(
            tool_result.get("tool")
            or tool_result.get("tool_name")
            or tool_result.get("name")
        )

    if event_type.startswith("tool."):
        return _clean_tool_name(payload.get("tool_name"))
    return ""


def _actor_for_tool(tool_name: str) -> dict[str, str | None]:
    clean_name = _normalize_tool_name(tool_name)
    # edition:personal begin media
    if clean_name in _SPOTIFY_TOOL_NAMES:
        return {
            "actor_type": "integration",
            "actor_key": "spotify",
            "actor_label": "Spotify連携",
        }
    # edition:personal end media
    if clean_name:
        return {
            "actor_type": "tool",
            "actor_key": clean_name,
            "actor_label": DIRECT_TOOL_LABELS.get(
                clean_name,
                _humanize_key(clean_name),
            ),
        }
    return {
        "actor_type": "assistant",
        "actor_key": "main",
        "actor_label": "メインエージェント",
    }


def _actor_for_event(run: AgentRun, event: AgentRunEvent) -> dict[str, str | None]:
    payload = event.payload if isinstance(event.payload, dict) else {}
    actor_key = _clean_tool_name(
        payload.get("agent_instance_key")
        or payload.get("actor_instance_key")
        or payload.get("actor_key")
    )
    if actor_key:
        return {
            "actor_type": str(payload.get("actor_type") or "agent"),
            "actor_key": actor_key,
            "actor_label": str(
                payload.get("agent_label")
                or payload.get("actor_label")
                or actor_key
            ),
        }

    tool_name = _event_tool_name(event.event_type, payload)
    if tool_name:
        return _actor_for_tool(tool_name)

    if event.event_type.startswith("run.queued"):
        return {
            "actor_type": "system",
            "actor_key": "system",
            "actor_label": "システム",
        }
    return {
        "actor_type": "assistant",
        "actor_key": "main",
        "actor_label": "メインエージェント",
    }


def _event_action(event_type: str, tool_label: str | None = None) -> str:
    if event_type == "run.queued":
        return "実行をキューに追加"
    if event_type == "run.started":
        return "応答生成を開始"
    if event_type == "run.succeeded":
        return "応答生成を完了"
    if event_type == "run.failed":
        return "応答生成に失敗"
    if event_type == "run.cancelled":
        return "応答生成を停止"
    if event_type.endswith(".ignored"):
        return "状態更新を無視"
    if event_type == "stream.stream_start":
        return "ストリームを開始"
    if event_type == "stream.tool_start":
        return f"{tool_label or 'ツール'}を実行開始"
    if event_type == "stream.tool_end":
        return f"{tool_label or 'ツール'}の実行完了"
    if event_type == "stream.stream_end":
        return "ストリームを完了"
    if event_type == "stream.stream_cancelled":
        return "ストリームを停止"
    if event_type == "stream.assistant_text":
        return "途中経過"
    if event_type == "stream.thinking":
        return "思考"
    if event_type == "stream.reasoning_progress":
        return "推論状況を更新"
    if event_type == "stream.status_update":
        return "進捗を更新"
    if event_type == "stream.steering_update":
        return "追加指示を受信"
    if event_type == "stream.agentic_review":
        return "回答の完了を確認"
    if event_type == "stream.llm_timing":
        return "モデル呼び出しを計測"
    if event_type.startswith("stream."):
        # Provider/engine stream events are internal protocol names; never
        # surface the raw name as a user-facing label.
        return "処理状況を記録"
    if event_type == "tool.end":
        return f"{tool_label or 'ツール'}の結果を記録"
    if event_type == "tool.failed":
        return f"{tool_label or 'ツール'}の失敗を記録"
    return _humanize_key(event_type)


def _timeline_event_display_status(event: AgentRunEvent) -> str | None:
    if event.event_type == "run.queued":
        return "recorded"
    if event.event_type == "run.started":
        return "started"
    if event.status in {"queued", "running", "tool"}:
        if event.event_type.endswith("_start") or event.event_type.endswith(".started"):
            return "started"
        return "recorded"
    return event.status


def _timeline_event_message(
    message: str | None,
    *,
    raw_tool_name: str,
    tool_name: str,
) -> str | None:
    if (
        message
        and tool_name == "shell_command"
        and raw_tool_name
        and raw_tool_name in message
    ):
        return message.replace(raw_tool_name, tool_name)
    return message


def _timeline_event_visibility(
    event_type: str,
    payload: dict[str, Any],
) -> str:
    """Separate concise user-facing progress from the complete audit trail."""

    if event_type == "stream.assistant_text":
        return "normal"
    if event_type == "stream.thinking":
        kind = str(payload.get("kind") or "").strip().lower()
        if (
            kind in {"summary", "reasoning_summary"}
            or payload.get("is_summary") is True
            or payload.get("reasoning_summary") is True
        ):
            return "normal"
        return "audit"

    explicit = str(
        payload.get("visibility")
        or payload.get("display_kind")
        or ""
    ).strip().lower()
    if explicit in {"normal", "audit"}:
        return explicit
    if payload.get("user_visible") is True:
        return "normal"

    # Only normalized, actionable summaries are promoted.  Provider JSONL,
    # turn/session/item lifecycle, unknown CLI statuses and the completion
    # review decision (``stream.agentic_review``; the live WebSocket view never
    # shows it either) remain audit-only.
    return "audit"


def _timeline_event_item(run: AgentRun, event: AgentRunEvent) -> dict[str, Any]:
    payload = event.payload if isinstance(event.payload, dict) else {}
    if event.event_type == "stream.thinking" and (
        str(payload.get("kind") or "").strip().lower() == "reasoning_summary"
        or payload.get("is_summary") is True
        or payload.get("reasoning_summary") is True
    ):
        payload = {**payload, "kind": "summary"}
    raw_tool_name = _event_tool_name(event.event_type, payload)
    tool_name = _normalize_tool_name(raw_tool_name)
    raw_display_tool_name = (
        raw_tool_name
        if raw_tool_name and raw_tool_name != tool_name
        else _payload_shell_command(payload)
    )
    actor = _actor_for_event(run, event)
    provider = _payload_text(payload, "provider", "agent_provider", "model_provider")
    model = _model_text(payload, "model", "agent_model", "model_name")
    if actor["actor_key"] == "main":
        provider = provider or run.provider or ""
        model = model or _model_text({"model": run.model}, "model")
    tool_label = (
        str(actor["actor_label"])
        if tool_name and actor.get("actor_label")
        else None
    )
    item: dict[str, Any] = {
        "id": f"event:{event.id}",
        "source": "event",
        "run_id": str(event.run_id),
        "sequence": event.sequence,
        "event_type": event.event_type,
        "visibility": _timeline_event_visibility(event.event_type, payload),
        "status": event.status,
        "display_status": _timeline_event_display_status(event),
        "actor_type": actor["actor_type"],
        "actor_key": actor["actor_key"],
        "actor_label": actor["actor_label"],
        "provider": provider or None,
        "model": model or None,
        "mode": _payload_text(
            payload, "mode", "model_mode", "reasoning_effort", "effort"
        ) or None,
        "routing_profile": _payload_text(
            payload, "routing_profile", "routing_profile_id"
        )
        or None,
        "pool": _payload_text(payload, "pool", "pool_id") or None,
        "credential_profile": _payload_text(
            payload, "credential_profile", "credential_profile_id"
        )
        or None,
        "candidate": _payload_text(payload, "candidate", "candidate_id") or None,
        "quota_pool_ids": list(payload.get("quota_pool_ids") or []),
        "fallback_count": int(payload.get("fallback_count") or 0),
        "action": _event_action(event.event_type, tool_label),
        "message": _timeline_event_message(
            event.message,
            raw_tool_name=raw_display_tool_name,
            tool_name=tool_name,
        ),
        "tool_name": tool_name or None,
        "raw_tool_name": (
            raw_display_tool_name if raw_display_tool_name else None
        ),
        "tool_call_id": _event_operation_key(event) or None,
        "arguments": _event_tool_arguments(payload),
        "result": _event_tool_result(payload),
        "result_preview": _clip(_event_tool_result(payload), max_chars=1200),
        "error": _event_tool_error(payload),
        "payload": _jsonable(payload),
        "created_at": _dt(event.created_at),
    }
    return item


def _timeline_tool_call_item(
    run: AgentRun,
    tool_call: AgentRunToolCall,
    *,
    operation_id: str | None = None,
    operation_started_at: datetime | None = None,
    operation_ended_at: datetime | None = None,
    operation_end_payload: dict[str, Any] | None = None,
    operation_end_status: Any = None,
) -> dict[str, Any]:
    raw_tool_name = _clean_tool_name(tool_call.tool_name)
    tool_name = _normalize_tool_name(raw_tool_name)
    actor = _actor_for_tool(tool_name)
    metadata = tool_call.result_metadata if isinstance(tool_call.result_metadata, dict) else {}
    arguments = tool_call.arguments or {}
    if tool_name == "shell_command" and raw_tool_name != tool_name:
        arguments = dict(arguments)
        arguments.setdefault("command", raw_tool_name)
    end_success, end_error, end_result, end_explicit = _tool_payload_outcome(
        operation_end_payload,
        event_status=operation_end_status,
        completed=operation_end_payload is not None,
    )
    durable_success, durable_error, durable_result, durable_explicit = _tool_payload_outcome(
        metadata,
    )
    # Concrete tool evidence wins. A bare legacy end event defers to the
    # durable ToolCall, and the parent run status is deliberately ignored.
    if end_error or (end_explicit and end_success is False):
        success = False
        error = end_error
    elif durable_error or (durable_explicit and durable_success is False):
        success = False
        error = durable_error
    elif end_explicit:
        success = bool(end_success)
        error = None
    elif durable_explicit:
        success = bool(durable_success)
        error = None
    else:
        success = bool(tool_call.success)
        error = None
    # Keep the durable audit result as the primary display value. Older
    # streams may contain a truncated/provider-specific end preview.
    result = _clip(tool_call.result) or durable_result or end_result
    budget_receipt_summary = BUDGET_RECEIPT_TIMELINE_SUMMARIES.get(tool_name)
    if budget_receipt_summary is not None:
        # Never print the receipt's structured JSON (error_code, token state,
        # limits) in the user-facing timeline.
        result = budget_receipt_summary
        error = None
    started_at = tool_call.started_at or operation_started_at
    ended_at = tool_call.ended_at or operation_ended_at
    duration_ms = tool_call.duration_ms
    if duration_ms is None and started_at and ended_at and ended_at >= started_at:
        duration_ms = int((ended_at - started_at).total_seconds() * 1000)
    return {
        "id": operation_id or f"tool:{tool_call.id}",
        "source": "tool_call",
        "run_id": str(tool_call.run_id),
        "event_id": str(tool_call.event_id) if tool_call.event_id else None,
        "event_type": "tool_call",
        "visibility": "normal",
        "status": "succeeded" if success else "failed",
        "display_status": "succeeded" if success else "failed",
        "actor_type": actor["actor_type"],
        "actor_key": actor["actor_key"],
        "actor_label": actor["actor_label"],
        "provider": _payload_text(
            metadata,
            "provider",
            "agent_provider",
            "model_provider",
        )
        or run.provider
        or None,
        "model": _model_text(metadata, "model", "agent_model", "model_name")
        or _model_text({"model": run.model}, "model")
        or None,
        "mode": _payload_text(metadata, "mode", "model_mode", "reasoning_effort") or None,
        "action": _tool_operation_label(tool_name, actor.get("actor_label")),
        "message": tool_name,
        "tool_name": tool_name,
        "raw_tool_name": raw_tool_name if raw_tool_name != tool_name else None,
        "tool_call_id": tool_call.tool_call_id,
        "arguments": arguments,
        "result": result,
        "result_preview": _clip(result, max_chars=1200),
        "error": error,
        "success": success,
        "mutation_confirmed": bool(tool_call.mutation_confirmed),
        "duration_ms": duration_ms,
        "payload": metadata,
        "created_at": _dt(tool_call.created_at),
        "started_at": _dt(started_at),
        "ended_at": _dt(ended_at),
    }


def build_agent_run_timeline(run: AgentRun) -> list[dict[str, Any]]:
    """Build UI work records, correlating lifecycle events into one operation."""

    items: list[tuple[datetime, int, dict[str, Any]]] = []
    events = sorted(
        list(getattr(run, "events", []) or []),
        key=lambda event: (event.created_at or datetime.min, int(event.sequence or 0)),
    )
    tool_calls = sorted(
        list(getattr(run, "tool_calls", []) or []),
        key=lambda call: call.created_at or call.started_at or datetime.min,
    )

    tool_operations: list[dict[str, Any]] = []
    open_tool_operations: dict[str, list[dict[str, Any]]] = {}
    interrupted_status = run.status if run.status in {"failed", "cancelled"} else None

    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        event_type = event.event_type
        created_at = event.created_at or datetime.min

        if event_type in {"stream.tool_start", "stream.tool_end"}:
            raw_tool_name = _event_tool_name(event_type, payload)
            tool_name = _normalize_tool_name(raw_tool_name)
            stable_id = _event_operation_key(event)
            queue_key = f"id:{stable_id}" if stable_id else f"name:{tool_name}"
            if event_type == "stream.tool_start":
                signature = (
                    raw_tool_name
                    if _looks_like_shell_command(raw_tool_name)
                    else _payload_shell_command(payload)
                    or json.dumps(
                        _event_tool_arguments(payload),
                        sort_keys=True,
                        ensure_ascii=False,
                    )
                )
                current_queue = open_tool_operations.get(queue_key, [])
                if not stable_id and current_queue:
                    previous = current_queue[-1]
                    previous_start = previous.get("start")
                    previous_at = previous_start.created_at if previous_start else None
                    is_immediate_duplicate = (
                        previous.get("signature") == signature
                        and previous_at is not None
                        and event.created_at is not None
                        and 0
                        <= (event.created_at - previous_at).total_seconds()
                        <= 0.05
                    )
                    if is_immediate_duplicate:
                        continue
                operation = {
                    "start": event,
                    "end": None,
                    "key": queue_key,
                    "tool_name": tool_name,
                    "signature": signature,
                    "used": False,
                }
                tool_operations.append(operation)
                open_tool_operations.setdefault(queue_key, []).append(operation)
            else:
                queue = open_tool_operations.get(queue_key, [])
                operation = None
                signature = (
                    raw_tool_name
                    if _looks_like_shell_command(raw_tool_name)
                    else _payload_shell_command(payload)
                    or json.dumps(
                        _event_tool_arguments(payload),
                        sort_keys=True,
                        ensure_ascii=False,
                    )
                )
                if not stable_id:
                    matching_index = next(
                        (
                            index
                            for index, candidate in enumerate(queue)
                            if candidate.get("signature") == signature
                        ),
                        None,
                    )
                    if matching_index is not None:
                        operation = queue.pop(matching_index)
                if operation is None:
                    # Older starts did not carry an id while newer adapters
                    # may put it only on the end/result. Match those records
                    # by the legacy name/signature queue, but never attach an
                    # explicitly-correlated end to a different id.
                    candidates = [
                        candidate
                        for candidate in tool_operations
                        if candidate.get("end") is None
                        and candidate.get("tool_name") == tool_name
                        and str(candidate.get("key") or "").startswith("name:")
                        and candidate.get("signature") == signature
                    ]
                    if stable_id and len(candidates) != 1:
                        candidates = []
                    if not candidates:
                        legacy_candidates = [
                            candidate
                            for candidate in tool_operations
                            if candidate.get("end") is None
                            and candidate.get("tool_name") == tool_name
                            and str(candidate.get("key") or "").startswith("name:")
                        ]
                        # A unique legacy start can safely be paired with a
                        # newly-correlated end even when older history did
                        # not retain its arguments. With multiple candidates,
                        # require the signature to avoid cross-pairing.
                        if not stable_id or len(legacy_candidates) == 1:
                            candidates = legacy_candidates
                    if candidates:
                        candidate_key = str(candidates[0].get("key") or "")
                        queue = open_tool_operations.get(candidate_key, [])
                        queue_key = candidate_key
                        try:
                            operation = queue.pop(queue.index(candidates[0]))
                        except (ValueError, IndexError):
                            operation = candidates[0]
                if operation is None:
                    operation = queue.pop(0) if queue else {
                        "start": None,
                        "end": None,
                        "key": queue_key,
                        "tool_name": tool_name,
                        "used": False,
                    }
                if not queue:
                    open_tool_operations.pop(queue_key, None)
                if operation not in tool_operations:
                    tool_operations.append(operation)
                operation["end"] = event
            continue

        if event_type in {"tool.end", "tool.failed"}:
            # AgentRunToolCall が実内容を保持するため、記録ライフサイクルは表示しない。
            continue

        items.append((created_at, int(event.sequence or 0), _timeline_event_item(run, event)))


    for index, tool_call in enumerate(tool_calls):
        tool_name = _normalize_tool_name(_clean_tool_name(tool_call.tool_name))
        correlation_id = str(tool_call.tool_call_id or "")
        call_arguments = tool_call.arguments if isinstance(tool_call.arguments, dict) else {}
        call_signature = (
            _clean_tool_name(tool_call.tool_name)
            if _looks_like_shell_command(_clean_tool_name(tool_call.tool_name))
            else json.dumps(call_arguments, sort_keys=True, ensure_ascii=False)
        )
        candidates = [
            operation
            for operation in tool_operations
            if not operation["used"]
            and operation["tool_name"] == tool_name
            and (
                operation["key"] == f"id:{correlation_id}"
                if correlation_id
                else operation.get("signature") == call_signature
            )
        ]
        if not candidates and not correlation_id:
            candidates = [
                operation
                for operation in tool_operations
                if not operation["used"] and operation["tool_name"] == tool_name
            ]
        if not candidates and correlation_id:
            candidates = [
                operation
                for operation in tool_operations
                if not operation["used"]
                and operation["tool_name"] == tool_name
                and operation["key"].startswith("name:")
            ]
        operation = candidates[0] if candidates else None
        if operation:
            operation["used"] = True
        start = operation.get("start") if operation else None
        end = operation.get("end") if operation else None
        operation_id = (
            f"operation:tool:{start.id if start else end.id}"
            if start or end
            else None
        )
        created_at = (
            (start.created_at if start else None)
            or tool_call.started_at
            or tool_call.created_at
            or datetime.min
        )
        items.append(
            (
                created_at,
                100000 + index,
                _timeline_tool_call_item(
                    run,
                    tool_call,
                    operation_id=operation_id,
                    operation_started_at=start.created_at if start else None,
                    operation_ended_at=end.created_at if end else None,
                    operation_end_payload=(
                        end.payload if end and isinstance(end.payload, dict) else None
                    ),
                    operation_end_status=end.status if end else None,
                ),
            )
        )

    for operation in tool_operations:
        if operation["used"]:
            continue
        start = operation.get("start")
        end = operation.get("end")
        base_event = end or start
        if base_event is None:
            continue
        item = _timeline_event_item(run, base_event)
        start_payload = start.payload if start and isinstance(start.payload, dict) else {}
        end_payload = end.payload if end and isinstance(end.payload, dict) else {}
        started_at = start.created_at if start else None
        ended_at = end.created_at if end else run.ended_at if interrupted_status else None
        duration_ms = None
        if started_at and ended_at and ended_at >= started_at:
            duration_ms = int((ended_at - started_at).total_seconds() * 1000)
        end_success, end_error, result, _end_explicit = _tool_payload_outcome(
            end_payload,
            event_status=end.status if end else None,
            completed=end is not None,
        )
        if end is None:
            status = interrupted_status or "running"
            display_status = interrupted_status or "started"
            error = (
                str(run.error)
                if interrupted_status == "failed" and run.error
                else None
            )
            success = False if interrupted_status == "failed" else None
        else:
            status = "failed" if end_success is False else "succeeded"
            display_status = status
            error = end_error
            success = False if end_success is False else True
        tool_name = str(operation.get("tool_name") or item.get("tool_name") or "")
        item.update(
            {
                "id": f"operation:tool:{start.id if start else end.id}",
                "event_type": "tool_operation",
                "visibility": "normal",
                "status": status,
                "display_status": display_status,
                "action": _tool_operation_label(tool_name, item.get("actor_label")),
                "message": None,
                "arguments": _event_tool_arguments(start_payload) or _event_tool_arguments(end_payload),
                "result": result,
                "result_preview": _clip(result, max_chars=1200),
                "error": error,
                "success": success,
                "duration_ms": duration_ms,
                "payload": {**_jsonable(start_payload), **_jsonable(end_payload)},
                "created_at": _dt(started_at or ended_at),
                "started_at": _dt(started_at),
                "ended_at": _dt(ended_at),
            }
        )
        items.append((started_at or ended_at or datetime.min, int(start.sequence if start else end.sequence or 0), item))

    return [
        item
        for _created_at, _order, item in sorted(
            items,
            key=lambda row: (row[0], row[1]),
        )
    ]


async def _insert_tool_call_if_absent(
    session: AsyncSession,
    values: Mapping[str, Any],
) -> bool:
    """Insert one tool-call audit row unless its (run_id, tool_call_id) exists.

    The unique constraint is the idempotency key, so an already-recorded call is
    skipped by ``ON CONFLICT DO NOTHING`` instead of raising (and logging a
    database error for) every repeated observation. A NULL ``tool_call_id`` never
    conflicts. Returns whether this call inserted the row.
    """

    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql_insert
    elif dialect == "sqlite":
        insert = sqlite_insert
    else:
        raise ValueError(f"agent_run_tool_call_dialect_unsupported:{dialect}")
    inserted_id = await session.scalar(
        insert(AgentRunToolCall)
        .values(**values)
        .on_conflict_do_nothing(
            index_elements=[AgentRunToolCall.run_id, AgentRunToolCall.tool_call_id]
        )
        .returning(AgentRunToolCall.id)
    )
    return inserted_id is not None


class AgentRunService:
    """Create and update durable agent execution records."""

    def __init__(self, db_manager: Any | None = None, *, config: Any | None = None) -> None:
        self._db_manager = db_manager
        self.config = config

    def _get_db_manager(self) -> Any:
        return self._db_manager or get_database_manager()

    async def _session(self) -> AsyncSession:
        db_manager = self._get_db_manager()
        value = db_manager.get_session()
        return await value if asyncio.iscoroutine(value) or hasattr(value, "__await__") else value

    async def _bind_chat_run_in_session(
        self,
        db_session: Any,
        run: AgentRun,
        *,
        conversation: Any | None = None,
        user_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        binding: Any | None = None,
        fresh_run: bool = False,
    ) -> None:
        """Bind a chat run to its conversation Agent and execution manifest."""

        if str(getattr(run, "run_type", "") or "") != "chat_turn" or run.session_id is None:
            return None
        if conversation is None:
            conversation = await db_session.get(ConversationSession, run.session_id)
        if conversation is None:
            # Legacy/unit fixtures may create a human chat run with only a
            # session UUID.  Typed Agent runs must still fail closed below;
            # without a session row there is no canonical Agent to bind.
            if run.agent_id is not None:
                raise ValueError("Session not found or deleted")
            return None
        if getattr(conversation, "deleted_at", None) is not None:
            raise ValueError("Session not found or deleted")
        if binding is None:
            from .chat_execution_adapter import _session_route_mapping

            resolved_agent, resolved_revision, binding = await _pin_session_agent_binding(
                db_session,
                conversation,
                user_id=user_id or getattr(run, "user_id", None),
                requested_agent_id=str(run.agent_id) if run.agent_id else None,
                requested_revision_id=(
                    str(run.agent_revision_id) if run.agent_revision_id else None
                ),
                config=self.config,
                _fresh_run=fresh_run,
                _existing_run=None if fresh_run else run,
                turn_route_override=(
                    _session_route_mapping(metadata.get("response_model"))
                    if fresh_run and isinstance(metadata, Mapping) else None
                ),
            )
        else:
            resolved_agent = parse_uuid(getattr(binding, "agent_id", None))
            resolved_revision = parse_uuid(getattr(binding, "agent_revision_id", None))
            if resolved_agent is None or resolved_revision is None:
                raise ValueError("conversation Agent binding snapshot is incomplete")
        if resolved_agent is None:
            return None
        run.agent_id = resolved_agent
        run.agent_revision_id = resolved_revision
        binding_projection = _binding_audit_projection(binding)
        if binding_projection:
            current_metadata = dict(run.run_metadata or {})
            current_metadata["agent_binding"] = binding_projection
            run.run_metadata = _safe_audit_metadata(
                current_metadata,
            )
            manifest = dict(run.resolved_execution_manifest or {})
            # Keep provider route evidence in the existing bounded manifest;
            # binding ID/hash remain audit metadata so the manifest stays a
            # reproducibility projection rather than a second authority.
            if binding_projection.get("route_snapshot"):
                from .agent_model_routing import execution_manifest_route_fields

                manifest.update(
                    execution_manifest_route_fields(binding_projection["route_snapshot"])
                )
            manifest.update(
                {
                    "agent_id": str(resolved_agent),
                    "agent_revision_id": str(resolved_revision),
                    "agent_revision_version": binding_projection.get("revision_version"),
                    "source": "conversation_agent",
                }
            )
            bounded_manifest = _bounded_execution_manifest(manifest)
            if fresh_run and bounded_manifest is not None:
                from .agent_model_routing import verified_agent_permission_controls
                actor_id = parse_uuid(user_id or getattr(run, "user_id", None))
                agent = await db_session.get(Agent, resolved_agent)
                revision = await db_session.get(AgentRevision, resolved_revision)
                actor = await db_session.get(User, actor_id) if actor_id else None
                owner_matches = (actor_id is not None and str(actor_id) == str(getattr(run, "user_id", ""))
                    and str(actor_id) == str(getattr(conversation, "user_id", ""))
                    and getattr(run, "project_id", None) == getattr(conversation, "project_id", None)
                    and actor is not None and getattr(actor, "is_active", None) is True)
                if owner_matches:
                    from ..memory.models import Project
                    from .agent_authority import owner_controls_scope_allowed
                    project_id = getattr(conversation, "project_id", None)
                    project = await db_session.get(Project, project_id) if project_id is not None else None
                    owner_matches = await owner_controls_scope_allowed(
                        db_session, actor_id=actor_id, project=project,
                        project_required=project_id is not None, project_permission="read",
                    )
                bounded_manifest["permission_controls_enabled"] = (
                    verified_agent_permission_controls(agent, revision, actor_id) if owner_matches else True
                )
            if bounded_manifest is not None and fresh_run:
                run.resolved_execution_manifest = bounded_manifest
                run.execution_manifest_hash = hashlib.sha256(
                    json.dumps(
                        bounded_manifest,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
        # Chat turns are audited as AgentRuns, not queued as jobs.
        return None































    async def create_run(
        self,
        *,
        session_id: str | None = None,
        user_id: str | None = None,
        client_message_id: str | None = None,
        request_fingerprint: str | None = None,
        project_id: str | None = None,
        context_project_hint_id: str | None = None,
        app_id: str | None = None,
        app_target_id: str | None = None,
        base_revision: str | None = None,
        result_revision: str | None = None,
        trigger_message_id: str | None = None,
        objective: str = "",
        run_type: str = "chat_turn",
        generation_profile: str | None = None,
        metadata: Dict[str, Any] | None = None,
        title: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        agent_id: str | None = None,
        agent_revision_id: str | None = None,
        expected_agent_id: Any = _EXPECTED_AGENT_OMITTED,
        expected_agent_provided: bool | None = None,
        task_id: str | None = None,
        work_item_id: str | None = None,
        work_item_attempt: int | None = None,
        previous_attempt_run_id: str | None = None,
        execution_manifest: Dict[str, Any] | None = None,
        execution_manifest_hash: str | None = None,
        db_session: Any = None,
    ) -> Dict[str, Any]:
        session = db_session if db_session is not None else await self._session()
        try:
            now = datetime.utcnow()
            context_hint_uuid = parse_uuid(context_project_hint_id)
            if context_project_hint_id not in (None, "") and context_hint_uuid is None:
                raise ValueError("invalid context_project_hint_id")
            locked_conversation = None
            if str(run_type or "chat_turn").strip() == "chat_turn" and session_id:
                session_uuid_for_lock = parse_uuid(session_id)
                if session_uuid_for_lock is None:
                    # Lightweight/legacy unauthenticated Chat adapters may
                    # carry symbolic session labels.  Preserve their
                    # human-only bookkeeping path as an orphan-free Run with
                    # a NULL canonical session; any typed Agent or expected
                    # binding still requires a real UUID and fails closed.
                    if agent_id is not None or expected_agent_provided:
                        raise ValueError("invalid session_id")
                else:
                    locked_conversation = (
                        await session.execute(
                            select(ConversationSession)
                            .where(
                                ConversationSession.id == session_uuid_for_lock,
                                ConversationSession.deleted_at.is_(None),
                            )
                            .with_for_update()
                        )
                    ).scalars().first()
                    if locked_conversation is None:
                        raise ValueError("Session not found or deleted")
                    _check_expected_agent_binding(
                        locked_conversation,
                        expected_agent_id=expected_agent_id,
                        expected_agent_provided=expected_agent_provided,
                    )

            agent_uuid = parse_uuid(agent_id)
            revision_uuid = parse_uuid(agent_revision_id)
            task_uuid = parse_uuid(task_id)
            work_item_uuid = parse_uuid(work_item_id)
            previous_attempt_uuid = parse_uuid(previous_attempt_run_id)
            if work_item_attempt is not None:
                try:
                    work_item_attempt = int(work_item_attempt)
                except (TypeError, ValueError) as exc:
                    raise ValueError("invalid work_item_attempt") from exc
                if work_item_attempt < 1:
                    raise ValueError("work_item_attempt must be positive")
            if task_id and task_uuid is None:
                raise ValueError("invalid task_id")
            if work_item_id and work_item_uuid is None:
                raise ValueError("invalid work_item_id")
            if previous_attempt_run_id and previous_attempt_uuid is None:
                raise ValueError("invalid previous_attempt_run_id")
            if agent_revision_id and revision_uuid is None:
                raise ValueError("invalid agent_revision_id")
            if agent_id and agent_uuid is None:
                raise ValueError("invalid agent_id")
            if revision_uuid is not None and agent_uuid is None:
                raise ValueError("agent_revision_id requires agent_id")
            if agent_uuid is not None and revision_uuid is None:
                # A shared-group turn passes only the selected Agent; the
                # exact revision is pinned by _bind_chat_run_in_session in
                # this same transaction (contract §2).  Every other typed
                # run still requires an exact AgentRevision up front.
                if not (
                    locked_conversation is not None
                    and getattr(locked_conversation, "is_group_chat", False)
                ):
                    raise ValueError(
                        "typed Agent runs require an exact AgentRevision"
                    )
            existing_attempt = None
            agent_row = None
            # A legacy ``user_id`` is a human-only column.  Reject a UUID that
            # resolves to an Agent even when the caller omitted the typed
            # ``agent_id`` field; otherwise a client can silently impersonate
            # an Agent by writing its ID through the old column.
            user_uuid_candidate = parse_uuid(user_id)
            if user_uuid_candidate is not None:
                user_agent_row = await session.get(Agent, user_uuid_candidate)
                if user_agent_row is not None:
                    raise ValueError("Agent IDs must not be stored in user_id")
            if agent_uuid is not None:
                agent_row = await session.get(Agent, agent_uuid)
                if agent_row is None or str(agent_row.state or "") != "active":
                    raise ValueError("agent is not active")
                if user_id and (
                    str(user_id).strip() == str(agent_uuid)
                    or parse_uuid(user_id) == agent_uuid
                ):
                    raise ValueError("Agent IDs must not be stored in user_id")
            revision_row = None
            if revision_uuid is not None:
                revision_row = await session.get(AgentRevision, revision_uuid)
                if revision_row is None or revision_row.agent_id != agent_uuid:
                    raise ValueError("agent revision is not bound to agent")
            _validate_typed_agent_actor(user_id=user_id, agent_row=agent_row)
            if previous_attempt_uuid is not None:
                previous_row = await session.get(AgentRun, previous_attempt_uuid)
                if previous_row is None:
                    raise ValueError("previous attempt run not found")
                if agent_uuid is not None and previous_row.agent_id != agent_uuid:
                    raise ValueError("previous attempt run belongs to another agent")
            if task_uuid is not None:
                task_row = await session.get(Task, task_uuid)
                if task_row is None:
                    raise ValueError("task not found")
                requested_project_uuid = parse_uuid(project_id)
                if requested_project_uuid is not None and task_row.project_id != requested_project_uuid:
                    raise ValueError("task does not belong to project")
            if work_item_uuid is not None:
                work_item_row = await session.get(AgentWorkItem, work_item_uuid)
                if work_item_row is None:
                    raise ValueError("work item not found")
                if (
                    agent_uuid is not None
                    and work_item_row.assigned_agent_id != agent_uuid
                ):
                    raise ValueError("work item is assigned to another agent")
                if agent_uuid is None and work_item_row.assigned_agent_id is not None:
                    raise ValueError("work item requires its typed Agent binding")
                if (
                    revision_uuid is not None
                    and work_item_row.agent_revision_id != revision_uuid
                ):
                    raise ValueError("work item is pinned to another Agent revision")
                if revision_uuid is None and work_item_row.agent_revision_id is not None:
                    raise ValueError("work item requires its pinned AgentRevision")
                if work_item_row.project_id is not None and work_item_row.project_id != parse_uuid(project_id):
                    raise ValueError("work item does not bind to project")
                if work_item_row.task_id is not None and work_item_row.task_id != task_uuid:
                    raise ValueError("work item does not bind to task")
                from ..memory.models.agent_work import is_job_work
                if is_job_work(work_item_row):
                    raise ValueError("Job attempts belong to the AoiDots runtime")
                if work_item_attempt is not None:
                    existing_attempt = (
                        await session.execute(
                            select(AgentRun)
                            .where(
                                AgentRun.work_item_id == work_item_uuid,
                                AgentRun.work_item_attempt == work_item_attempt,
                            )
                            .limit(1)
                        )
                    ).scalars().first()
            safe_manifest = _bounded_execution_manifest(execution_manifest)
            # A retry may reuse only the exact immutable manifest from its
            # DB predecessor; never trust the flag supplied by the caller.
            stored_source = (existing_attempt if existing_attempt is not None else
                previous_row if previous_attempt_uuid is not None else None)
            if stored_source is not None and safe_manifest is not None:
                stored = getattr(stored_source, "resolved_execution_manifest", None)
                digest = getattr(stored_source, "execution_manifest_hash", None)
                if (isinstance(stored, dict)
                        and (execution_manifest == stored or (stored_source is existing_attempt
                            and safe_manifest == {k: v for k, v in stored.items() if k != "permission_controls_enabled"}))
                        and getattr(stored_source, "agent_id", None) == agent_uuid
                        and getattr(stored_source, "agent_revision_id", None) == revision_uuid
                        and getattr(stored_source, "work_item_id", None) == work_item_uuid
                        and getattr(stored_source, "project_id", None) == parse_uuid(project_id)
                        and getattr(stored_source, "session_id", None) == parse_uuid(session_id)
                        and str(getattr(stored_source, "user_id", "") or "") == str(user_id or "")
                        and type(stored.get("permission_controls_enabled")) is bool
                        and hashlib.sha256(json.dumps(stored, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest() == digest):
                    safe_manifest["permission_controls_enabled"] = stored["permission_controls_enabled"]
            _validate_manifest_bindings(
                safe_manifest,
                agent_id=agent_uuid,
                revision_id=revision_uuid,
                task_id=task_uuid,
                work_item_id=work_item_uuid,
                project_id=parse_uuid(project_id),
            )
            safe_manifest_hash = None
            if safe_manifest is not None:
                computed_manifest_hash = hashlib.sha256(
                    json.dumps(
                        safe_manifest,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                if execution_manifest_hash and str(execution_manifest_hash).strip().lower() != computed_manifest_hash:
                    raise ValueError("execution_manifest_hash does not match manifest")
                safe_manifest_hash = computed_manifest_hash
            elif execution_manifest_hash:
                candidate_hash = str(execution_manifest_hash).strip().lower()
                if not re.fullmatch(r"[0-9a-f]{64}", candidate_hash):
                    raise ValueError("invalid execution_manifest_hash")
                safe_manifest_hash = candidate_hash

            if existing_attempt is not None:
                if (
                    existing_attempt.agent_id != agent_uuid
                    or existing_attempt.agent_revision_id != revision_uuid
                    or existing_attempt.task_id != task_uuid
                    or existing_attempt.project_id != parse_uuid(project_id)
                    or existing_attempt.previous_attempt_run_id != previous_attempt_uuid
                    or existing_attempt.run_type
                    != (str(run_type or "chat_turn").strip() or "chat_turn")
                    or existing_attempt.execution_manifest_hash != safe_manifest_hash
                ):
                    raise ValueError(
                        "work item attempt idempotency binding conflict"
                    )
                return existing_attempt.to_dict()

            if app_id and not base_revision:
                try:
                    from .app_git_service import AppGitService

                    base_revision = AppGitService().status(app_id).get("revision")
                except Exception:
                    # App workspace may not have been initialized yet; the run
                    # remains durable and the missing revision is explicit.
                    base_revision = None

            normalized_run_type = str(run_type or "chat_turn").strip() or "chat_turn"
            if context_hint_uuid is not None:
                metadata = dict(metadata or {})
                metadata["context_project_hint_id"] = str(context_hint_uuid)
            metadata = dict(metadata or {})
            safe_objective = str(objective or "")
            safe_title = str(title or "")[:255]
            run_values = dict(
                session_id=parse_uuid(session_id),
                trigger_message_id=parse_uuid(trigger_message_id),
                project_id=parse_uuid(project_id),
                app_id=parse_uuid(app_id),
                app_target_id=parse_uuid(app_target_id),
                agent_id=agent_uuid,
                agent_revision_id=revision_uuid,
                task_id=task_uuid,
                work_item_id=work_item_uuid,
                work_item_attempt=work_item_attempt,
                previous_attempt_run_id=previous_attempt_uuid,
                execution_manifest_hash=safe_manifest_hash,
                base_revision=str(base_revision).strip() if base_revision else None,
                result_revision=str(result_revision).strip() if result_revision else None,
                user_id=str(user_id) if user_id else None,
                client_message_id=(
                    str(client_message_id).strip() if client_message_id else None
                ),
                client_message_key=(
                    dispatch_client_message_key(client_message_id)
                    if client_message_id
                    else None
                ),
                request_fingerprint=request_fingerprint,
                run_type=normalized_run_type,
                status="queued",
                title=safe_title,
                objective=safe_objective,
                generation_profile=generation_profile,
                provider=provider,
                model=model,
                result={},
                validation={},
                run_metadata=_safe_audit_metadata(
                    metadata,
                ),
                created_at=now,
                updated_at=now,
                last_event_at=now,
            )
            # SQLAlchemy's JSON type serializes an explicit ``None`` as JSON
            # ``null`` on some dialects.  The nullable column must receive a
            # real SQL NULL so the migration check permits legacy/human runs
            # that have no execution manifest.
            if safe_manifest is not None:
                run_values["resolved_execution_manifest"] = safe_manifest
            run = AgentRun(**run_values)
            session.add(run)
            await session.flush()
            await self._bind_chat_run_in_session(
                session,
                run,
                conversation=locked_conversation,
                user_id=user_id,
                metadata=metadata,
                fresh_run=True,
            )
            if run.root_run_id is None:
                run.root_run_id = run.id
            session.add(
                AgentRunEvent(
                    run_id=run.id,
                    sequence=1,
                    event_type="run.queued",
                    status="queued",
                    message="Agent run queued",
                    payload={},
                    created_at=now,
                )
            )
            if db_session is None:
                await session.commit()
                await session.refresh(run)
            else:
                await session.flush()
            return run.to_dict()
        except IntegrityError as exc:
            if db_session is not None:
                raise
            await session.rollback()
            # The partial unique index is the cross-process idempotency fence
            # for one WorkItem attempt. If another worker committed first,
            # return its immutable AgentRun rather than creating a duplicate.
            if work_item_uuid is not None and work_item_attempt is not None:
                try:
                    winner = (
                        await session.execute(
                            select(AgentRun)
                            .where(
                                AgentRun.work_item_id == work_item_uuid,
                                AgentRun.work_item_attempt == work_item_attempt,
                            )
                            .limit(1)
                        )
                    ).scalars().first()
                    if winner is not None:
                        return winner.to_dict()
                except Exception:
                    pass
            if not client_message_id:
                logger.exception("Failed to create agent run")
            raise
        except Exception as exc:
            if db_session is not None:
                raise
            await session.rollback()
            if not (client_message_id and isinstance(exc, IntegrityError)):
                logger.exception("Failed to create agent run")
            raise
        finally:
            if db_session is None:
                await session.close()

    async def get_dispatch_run(
        self,
        *,
        session_id: str,
        user_id: str,
        client_message_id: str,
    ) -> Dict[str, Any] | None:
        session_uuid = parse_uuid(session_id)
        normalized_client_id = str(client_message_id or "").strip()
        if session_uuid is None or not normalized_client_id:
            return None
        client_message_key = dispatch_client_message_key(normalized_client_id)
        normalized_user_id = str(user_id or "").strip()
        if not normalized_user_id:
            return None
        session = await self._session()
        try:
            result = await session.execute(
                select(AgentRun).where(
                    AgentRun.session_id == session_uuid,
                    AgentRun.user_id == normalized_user_id,
                    AgentRun.client_message_key == client_message_key,
                )
            )
            run = result.scalars().first()
            return run.to_dict() if run else None
        finally:
            await session.close()

    async def create_or_get_dispatch_run(
        self,
        *,
        session_id: str,
        user_id: str,
        client_message_id: str,
        **run_kwargs: Any,
    ) -> tuple[Dict[str, Any], bool]:
        """DB unique制約をclaimとして同一mobile dispatchを原子的に一意化する。"""
        normalized_client_id = str(client_message_id or "").strip()
        if not normalized_client_id:
            run = await self.create_run(
                session_id=session_id,
                user_id=user_id,
                **run_kwargs,
            )
            return run, True
        try:
            run = await self.create_run(
                session_id=session_id,
                user_id=user_id,
                client_message_id=normalized_client_id,
                **run_kwargs,
            )
            return run, True
        except IntegrityError:
            # PostgreSQLは競合INSERTのtransaction終了を待ってからunique violationを
            # 返すため、このSELECTはwinnerがcommitした同じrunを取得する。
            existing = await self.get_dispatch_run(
                session_id=session_id,
                user_id=user_id,
                client_message_id=normalized_client_id,
            )
            if existing is None:
                raise
            return existing, False

    async def create_or_get_dispatch_turn(
        self,
        *,
        session_id: str,
        client_message_id: str,
        content: str,
        message_metadata: Dict[str, Any],
        sender_type: str | None,
        sender_id: str | None,
        sender_display_name: str | None,
        edit_message_id: str | None,
        outbox_payload: Dict[str, Any],
        request_fingerprint: str,
        persisted_user_message_id: str | None = None,
        user_id: str | None = None,
        project_id: str | None = None,
        context_project_hint_id: str | None = None,
        app_id: str | None = None,
        app_target_id: str | None = None,
        base_revision: str | None = None,
        result_revision: str | None = None,
        objective: str = "",
        generation_profile: str | None = None,
        metadata: Dict[str, Any] | None = None,
        agent_id: str | None = None,
        agent_revision_id: str | None = None,
        expected_agent_id: Any = _EXPECTED_AGENT_OMITTED,
        expected_agent_provided: bool | None = None,
        execution_manifest: Dict[str, Any] | None = None,
        execution_manifest_hash: str | None = None,
        session: Any | None = None,
    ) -> tuple[Dict[str, Any], str, bool]:
        """Create message, run and durable outbox in one transaction.

        The session row lock serializes branch placement. The unique run/outbox
        constraints remain the cross-process idempotency authority.
        """
        session_uuid = parse_uuid(session_id)
        normalized_client_id = str(client_message_id or "").strip()
        normalized_user_id = str(user_id or "").strip()
        normalized_fingerprint = str(request_fingerprint or "").strip()
        if (
            session_uuid is None
            or not normalized_client_id
            or not normalized_user_id
            or len(normalized_fingerprint) != 64
        ):
            raise ValueError(
                "valid session_id, user_id, client_message_id and fingerprint are required"
            )
        client_message_key = dispatch_client_message_key(normalized_client_id)

        owns_session = session is None
        db_session = session or await self._session()
        try:
            conversation_result = await db_session.execute(
                select(ConversationSession)
                .where(
                    ConversationSession.id == session_uuid,
                    ConversationSession.deleted_at.is_(None),
                )
                .with_for_update()
            )
            conversation = conversation_result.scalars().first()
            if conversation is None:
                raise ValueError("Session not found or deleted")
            hint_uuid = parse_uuid(context_project_hint_id)
            if context_project_hint_id and hint_uuid is None:
                raise ValueError("invalid context_project_hint_id")
            _check_expected_agent_binding(
                conversation,
                expected_agent_id=expected_agent_id,
                expected_agent_provided=expected_agent_provided,
            )

            existing_probe_result = await db_session.execute(
                select(AgentRun).where(
                    AgentRun.session_id == session_uuid,
                    AgentRun.client_message_key == client_message_key,
                    AgentRun.user_id == normalized_user_id,
                ).limit(1)
            )
            existing_probe = existing_probe_result.scalars().first()
            if existing_probe is not None:
                resolved_binding = await _resolve_existing_binding(
                    db_session,
                    existing_probe,
                    config=self.config,
                ) if existing_probe.agent_id else None
                resolved_agent_uuid = (
                    parse_uuid(existing_probe.agent_id) if existing_probe.agent_id else None
                )
                resolved_revision_uuid = (
                    parse_uuid(existing_probe.agent_revision_id)
                    if existing_probe.agent_revision_id
                    else None
                )
            else:
                from .chat_execution_adapter import _session_route_mapping

                resolved_agent_uuid, resolved_revision_uuid, resolved_binding = await _pin_session_agent_binding(
                    db_session,
                    conversation,
                    user_id=normalized_user_id,
                    requested_agent_id=agent_id,
                    requested_revision_id=agent_revision_id,
                    config=self.config,
                    _fresh_run=True,
                    turn_route_override=_session_route_mapping(outbox_payload.get("response_model")),
                )
                if resolved_agent_uuid is not None:
                    agent_id = str(resolved_agent_uuid)
                    agent_revision_id = str(resolved_revision_uuid)

            existing_result = await db_session.execute(
                select(AgentRun).where(
                    AgentRun.session_id == session_uuid,
                    AgentRun.client_message_key == client_message_key,
                )
            )
            matching_runs = list(existing_result.scalars().all())
            existing = next(
                (
                    run
                    for run in matching_runs
                    if str(run.user_id or "") == normalized_user_id
                ),
                matching_runs[0] if matching_runs else None,
            )
            if existing is not None:
                if str(existing.user_id or "") != normalized_user_id:
                    raise DispatchConflictError(
                        "client_message_id belongs to another principal"
                    )
                if (
                    existing.request_fingerprint
                    and existing.request_fingerprint != normalized_fingerprint
                ):
                    raise DispatchConflictError(
                        "client_message_id was reused with a different request"
                    )
                requested_agent_uuid = parse_uuid(agent_id)
                requested_revision_uuid = parse_uuid(agent_revision_id)
                if agent_id and requested_agent_uuid is None:
                    raise ValueError("invalid agent_id")
                if agent_revision_id and requested_revision_uuid is None:
                    raise ValueError("invalid agent_revision_id")
                if agent_id and existing.agent_id != requested_agent_uuid:
                    raise DispatchConflictError("client_message_id was reused for another Agent")
                if agent_revision_id and existing.agent_revision_id != requested_revision_uuid:
                    raise DispatchConflictError("client_message_id was reused for another Agent revision")
                if existing.trigger_message_id is None:
                    raise RuntimeError("idempotent dispatch run is incomplete")
                # A historical human Chat run is intentionally independent of
                # a later session Agent selection.  Returning an idempotent
                # replay must never retrofit an Agent identity for that old
                # run. Only typed Agent runs may restore their binding.
                if existing.agent_id is not None:
                    await self._bind_chat_run_in_session(
                        db_session,
                        existing,
                        conversation=conversation,
                        user_id=normalized_user_id,
                        metadata=metadata,
                        binding=resolved_binding,
                    )
                trigger_message = (await db_session.execute(
                    select(ConversationMessage).where(
                        ConversationMessage.id == existing.trigger_message_id,
                        ConversationMessage.session_id == session_uuid,
                    )
                )).scalars().first()
                message_created_at = (
                    trigger_message.created_at if trigger_message is not None else None
                )
                if owns_session:
                    await db_session.commit()
                else:
                    await db_session.flush()
                result = existing.to_dict()
                result["trigger_message_created_at"] = message_created_at
                return result, str(existing.trigger_message_id), False

            message = None
            message_uuid = parse_uuid(persisted_user_message_id)
            if persisted_user_message_id:
                if message_uuid is None:
                    raise ValueError("invalid persisted user message")
                persisted_message = (
                    await db_session.execute(
                        select(ConversationMessage).where(
                            ConversationMessage.id == message_uuid,
                            ConversationMessage.session_id == session_uuid,
                            ConversationMessage.role == "user",
                        )
                    )
                ).scalars().first()
                if persisted_message is None:
                    raise ValueError("persisted user message does not match session")
            else:
                from ..memory.conversation_repository import ConversationRepository

                repository = ConversationRepository(db_session)
                await repository._ensure_linear_parent_links(db_session, session_id)
                parent_message_id = None
                branch_index = 0
                if edit_message_id:
                    edit_uuid = parse_uuid(edit_message_id)
                    original = (
                        await db_session.execute(
                            select(ConversationMessage).where(
                                ConversationMessage.id == edit_uuid,
                                ConversationMessage.session_id == session_uuid,
                                ConversationMessage.role == "user",
                            ).with_for_update().execution_options(populate_existing=True)
                        )
                    ).scalars().first()
                    if original is None:
                        raise ValueError("edit message does not match session")
                    message_metadata = original.edited_metadata(message_metadata)
                    await repository._deactivate_branch_from_message(
                        db_session,
                        str(original.id),
                    )
                    parent_message_id = original.parent_message_id
                    branch_index = await repository._count_branch_siblings(
                        db_session,
                        session_id,
                        str(parent_message_id) if parent_message_id else None,
                    )
                else:
                    parent = await repository._latest_active_message(
                        db_session,
                        session_id,
                    )
                    parent_message_id = parent.id if parent else None
                    branch_index = await repository._count_branch_siblings(
                        db_session,
                        session_id,
                        str(parent_message_id) if parent_message_id else None,
                    )

                message_uuid = uuid.uuid4()
                message = ConversationMessage(
                    id=message_uuid,
                    session_id=session_uuid,
                    role="user",
                    content=content,
                    parent_message_id=parent_message_id,
                    branch_index=branch_index,
                    is_active_branch=True,
                    message_metadata=_jsonable(message_metadata),
                    sender_type=sender_type,
                    sender_id=sender_id,
                    sender_display_name=sender_display_name,
                    created_at=datetime.utcnow(),
                    updated_at=datetime.utcnow(),
                )

            if app_id and not base_revision:
                try:
                    from .app_git_service import AppGitService

                    base_revision = AppGitService().status(app_id).get("revision")
                except Exception:
                    base_revision = None

            now = datetime.utcnow()
            run_id = uuid.uuid4()
            typed_agent_uuid = parse_uuid(agent_id)
            typed_revision_uuid = parse_uuid(agent_revision_id)
            if agent_id and typed_agent_uuid is None:
                raise ValueError("invalid agent_id")
            if agent_revision_id and typed_revision_uuid is None:
                raise ValueError("invalid agent_revision_id")
            if typed_agent_uuid is not None and typed_revision_uuid is None:
                raise ValueError("typed Agent runs require an exact AgentRevision")
            # ``user_id`` is a legacy human-only field.  Reject any UUID that
            # already belongs to an Agent even when this dispatch payload has
            # no typed agent marker, preventing silent Agent impersonation.
            normalized_user_uuid = parse_uuid(normalized_user_id)
            if normalized_user_uuid is not None:
                user_agent_row = await db_session.get(Agent, normalized_user_uuid)
                if user_agent_row is not None:
                    raise ValueError("Agent IDs must not be stored in user_id")
            typed_agent_row = None
            if typed_agent_uuid is not None:
                typed_agent_row = await db_session.get(Agent, typed_agent_uuid)
                if typed_agent_row is None or str(typed_agent_row.state or "") != "active":
                    raise ValueError("agent is not active")
                if normalized_user_id == str(typed_agent_uuid) or parse_uuid(normalized_user_id) == typed_agent_uuid:
                    raise ValueError("Agent IDs must not be stored in user_id")
            typed_revision_row = None
            if typed_revision_uuid is not None:
                typed_revision_row = await db_session.get(AgentRevision, typed_revision_uuid)
                if typed_revision_row is None or typed_revision_row.agent_id != typed_agent_uuid:
                    raise ValueError("agent revision is not bound to agent")
            _validate_typed_agent_actor(
                user_id=normalized_user_id,
                agent_row=typed_agent_row,
            )
            safe_manifest = _bounded_execution_manifest(execution_manifest)
            _validate_manifest_bindings(
                safe_manifest,
                agent_id=typed_agent_uuid,
                revision_id=typed_revision_uuid,
                task_id=None,
                project_id=parse_uuid(project_id),
            )
            manifest_hash = None
            if safe_manifest is not None:
                manifest_hash = hashlib.sha256(
                    json.dumps(safe_manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ).hexdigest()
                if execution_manifest_hash and str(execution_manifest_hash).strip().lower() != manifest_hash:
                    raise ValueError("execution_manifest_hash does not match manifest")
            elif execution_manifest_hash:
                if not re.fullmatch(r"[0-9a-f]{64}", str(execution_manifest_hash).strip().lower()):
                    raise ValueError("invalid execution_manifest_hash")
                manifest_hash = str(execution_manifest_hash).strip().lower()
            durable_payload = {
                **outbox_payload,
                "agent_run_id": str(run_id),
                "persisted_user_message_id": str(message_uuid),
                "skip_user_persistence": True,
            }
            run_metadata = dict(metadata or {})
            run_values = dict(
                id=run_id,
                root_run_id=run_id,
                session_id=session_uuid,
                trigger_message_id=message_uuid,
                project_id=parse_uuid(project_id),
                app_id=parse_uuid(app_id),
                app_target_id=parse_uuid(app_target_id),
                agent_id=typed_agent_uuid,
                agent_revision_id=typed_revision_uuid,
                execution_manifest_hash=manifest_hash,
                base_revision=str(base_revision).strip() if base_revision else None,
                result_revision=str(result_revision).strip() if result_revision else None,
                user_id=normalized_user_id,
                client_message_id=normalized_client_id,
                client_message_key=client_message_key,
                request_fingerprint=normalized_fingerprint,
                run_type="chat_turn",
                status="queued",
                title="",
                objective=str(objective or ""),
                generation_profile=generation_profile,
                result={},
                validation={},
                run_metadata=_safe_audit_metadata(run_metadata),
                created_at=now,
                updated_at=now,
                last_event_at=now,
            )
            if safe_manifest is not None:
                run_values["resolved_execution_manifest"] = safe_manifest
            run = AgentRun(**run_values)
            run.dispatch_payload = _jsonable(durable_payload)
            run.dispatch_status = "pending"
            run.dispatch_attempts = 0
            run.dispatch_updated_at = now
            if message is not None:
                # agent_runs.trigger_message_id は conversation_messages への
                # FK。同一 flush に混ぜると run が先に INSERT されて
                # ForeignKeyViolation になるため、user message を先に確定させる。
                db_session.add(message)
                await db_session.flush()
                from ..features import Features

                if Features.autonomous_agent_runtime():
                    from .agent_automation_events import record_chat_message_event

                    await record_chat_message_event(db_session, message, conversation)
            db_session.add(run)
            await db_session.flush()
            await self._bind_chat_run_in_session(
                db_session, run, conversation=conversation,
                user_id=normalized_user_id,
                metadata=run.run_metadata if isinstance(run.run_metadata, Mapping) else run_metadata,
                binding=resolved_binding, fresh_run=True,
            )
            db_session.add(AgentRunEvent(
                run_id=run_id, sequence=1, event_type="run.queued",
                status="queued", message="Agent run queued", payload={}, created_at=now,
            ))
            if message is not None:
                await db_session.execute(
                    update(ConversationSession)
                    .where(ConversationSession.id == session_uuid)
                    .values(
                        message_count=ConversationSession.message_count + 1,
                        last_activity=_monotonic_activity(now),
                        # App開発チャットに限らず、エージェント実行中は
                        # サイドバーのアイコンを進行中表示へ切り替える。
                        # Session status is constrained to the existing UI
                        # contract.  A budget-blocked Run/Work remains typed
                        # ``blocked`` in its own ledger/projection.
                        development_status="working",
                    )
                )
            message_created_at = (message if message is not None else persisted_message).created_at
            if owns_session:
                await db_session.commit()
            else:
                await db_session.flush()
            result = run.to_dict()
            result["trigger_message_created_at"] = message_created_at
            return result, str(message_uuid), True
        except IntegrityError:
            if not owns_session:
                raise
            await db_session.rollback()
            existing = await self.get_dispatch_run(
                session_id=session_id,
                user_id=normalized_user_id,
                client_message_id=normalized_client_id,
            )
            if existing is None or not existing.get("trigger_message_id"):
                raise
            if (
                existing.get("request_fingerprint")
                and existing["request_fingerprint"] != normalized_fingerprint
            ):
                raise DispatchConflictError(
                    "client_message_id was reused with a different request"
                )
            trigger_message = (await db_session.execute(
                select(ConversationMessage).where(
                    ConversationMessage.id == parse_uuid(existing["trigger_message_id"]),
                    ConversationMessage.session_id == session_uuid,
                )
            )).scalars().first()
            existing["trigger_message_created_at"] = (
                trigger_message.created_at if trigger_message is not None else None
            )
            return existing, str(existing["trigger_message_id"]), False
        except Exception:
            if owns_session:
                await db_session.rollback()
            raise
        finally:
            if owns_session:
                await db_session.close()

    async def create_server_dispatch_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        request_fingerprint: str,
        **turn_kwargs: Any,
    ) -> tuple[Dict[str, Any], str, bool]:
        """Use the atomic dispatch transaction for legacy no-client-ID sends.

        Legacy callers had no client retry token.  Generate a server-owned
        per-request key and route through the same message/Run/Work/outbox
        transaction, preserving the old non-idempotent retry semantics while
        preventing a pre-saved user message from orphaning a failed Run.
        """

        server_key = f"server:{uuid.uuid4()}"
        return await self.create_or_get_dispatch_turn(
            session_id=session_id,
            user_id=user_id,
            client_message_id=server_key,
            request_fingerprint=request_fingerprint,
            **turn_kwargs,
        )

    async def list_recoverable_dispatch_run_ids(
        self,
        *,
        limit: int = 50,
    ) -> list[str]:
        """List pending or expired deliveries; claim remains a separate CAS."""
        now = datetime.utcnow()
        session = await self._session()
        try:
            result = await session.execute(
                select(AgentRun.id)
                .where(
                    or_(
                        AgentRun.dispatch_status == "pending",
                        and_(
                            AgentRun.dispatch_status == "claimed",
                            AgentRun.dispatch_lease_expires_at < now,
                        ),
                    )
                )
                .order_by(AgentRun.created_at)
                .limit(max(1, min(int(limit), 500)))
            )
            return [str(run_id) for run_id in result.scalars().all()]
        finally:
            await session.close()

    async def purge_delivered_dispatches(
        self,
        *,
        older_than_seconds: float = DISPATCH_OUTBOX_RETENTION_SECONDS,
        limit: int = 500,
    ) -> int:
        """Bound outbox growth without removing AgentRun idempotency records."""
        cutoff = datetime.utcnow() - timedelta(
            seconds=max(0.0, older_than_seconds)
        )
        candidate_run_ids = (
            select(AgentRun.id)
            .where(
                AgentRun.dispatch_status == "delivered",
                AgentRun.dispatch_delivered_at.is_not(None),
                AgentRun.dispatch_delivered_at < cutoff,
            )
            .order_by(AgentRun.dispatch_delivered_at)
            .limit(max(1, min(int(limit), 5_000)))
        )
        session = await self._session()
        try:
            result = await session.execute(
                update(AgentRun).where(
                    AgentRun.id.in_(candidate_run_ids)
                ).values(dispatch_payload=None, dispatch_status=None, dispatch_updated_at=datetime.utcnow())
            )
            await session.commit()
            return int(result.rowcount or 0)
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def claim_dispatch_delivery(
        self,
        *,
        run_id: str,
        lease_seconds: float = 5.0,
        max_attempts: int = DISPATCH_MAX_ATTEMPTS,
    ) -> Dict[str, Any] | None:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return None
        now = datetime.utcnow()
        lease_token = str(uuid.uuid4())
        safe_max_attempts = max(1, min(int(max_attempts or DISPATCH_MAX_ATTEMPTS), 100))
        session = await self._session()
        try:
            result = await session.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_uuid,
                    or_(
                        AgentRun.dispatch_status == "pending",
                        and_(
                            AgentRun.dispatch_status == "claimed",
                            AgentRun.dispatch_lease_expires_at < now,
                        ),
                    ),
                    AgentRun.dispatch_attempts < safe_max_attempts,
                )
                .values(
                    dispatch_status="claimed",
                    dispatch_lease_owner=_DISPATCH_PROCESS_ID,
                    dispatch_lease_token=lease_token,
                    dispatch_lease_expires_at=now
                    + timedelta(seconds=max(0.1, lease_seconds)),
                    dispatch_attempts=AgentRun.dispatch_attempts + 1,
                    dispatch_updated_at=now,
                )
                .returning(AgentRun.dispatch_payload)
            )
            payload = result.scalar_one_or_none()
            await session.commit()
            if payload is None:
                # If the row exists but exhausted its retry budget, transition
                # it to a durable dead letter and terminalize the run.  A
                # missing/non-eligible row remains a harmless no-op.
                await self.deadletter_dispatch(
                    run_id,
                    reason="Dispatch retry budget exhausted",
                    max_attempts=safe_max_attempts,
                )
                return None
            return {
                "lease_token": lease_token,
                "lease_owner": _DISPATCH_PROCESS_ID,
                "lease_expires_at": now + timedelta(seconds=max(0.1, lease_seconds)),
                "run_id": str(run_uuid),
                "payload": dict(payload or {}),
            }
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def deadletter_dispatch(
        self, run_id: str | None, *, reason: str = "Dispatch retry budget exhausted",
        max_attempts: int = DISPATCH_MAX_ATTEMPTS,
    ) -> bool:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return False
        now = datetime.utcnow()
        safe_reason = sanitize_durable_error_text(reason)
        safe_max_attempts = max(1, min(int(max_attempts or DISPATCH_MAX_ATTEMPTS), 100))
        session = await self._session()
        try:
            run = await session.get(AgentRun, run_uuid, with_for_update=True)
            if run is None or run.dispatch_status not in {"pending", "claimed"} or int(run.dispatch_attempts or 0) < safe_max_attempts:
                return False
            if (run.dispatch_status == "claimed" and run.dispatch_lease_expires_at is not None
                    and run.dispatch_lease_expires_at > now):
                return False
            run.dispatch_status = DISPATCH_DEADLETTER_STATUS
            run.dispatch_lease_owner = run.dispatch_lease_token = run.dispatch_lease_expires_at = None
            run.dispatch_updated_at = now
            if run.status not in RUN_TERMINAL_STATUSES:
                run.status = "failed"
                run.error = safe_reason
                run.ended_at = run.ended_at or now
                run.updated_at = now
                run.result = {**(dict(run.result) if isinstance(run.result, Mapping) else {}),
                    "source": "dispatch_deadletter", "run_id": str(run.id),
                    "safe_error_code": "dispatch_deadletter", "outcome_classification": "permanent"}
                await self._append_event(session, run, "dispatch.deadlettered", status="failed",
                    message=safe_reason, payload={"attempts": run.dispatch_attempts, "max_attempts": safe_max_attempts})
                await self._append_event(session, run, "run.failed", status="failed",
                    message=safe_reason, payload={"reason": "dispatch_deadletter"})
            await session.commit()
            return True
        except Exception:
            await session.rollback()
            logger.warning("Failed to dead-letter dispatch: %s", run_id, exc_info=True)
            return False
        finally:
            await session.close()

    async def mark_dispatch_delivered(
        self,
        *,
        run_id: str,
        lease_token: str,
    ) -> bool:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return False
        now = datetime.utcnow()
        session = await self._session()
        try:
            result = await session.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_uuid,
                    AgentRun.dispatch_status == "claimed",
                    AgentRun.dispatch_lease_token == lease_token,
                )
                .values(
                    dispatch_status="delivered",
                    dispatch_delivered_at=now,
                    dispatch_lease_owner=None,
                    dispatch_lease_token=None,
                    dispatch_lease_expires_at=None,
                    dispatch_updated_at=now,
                )
            )
            await session.commit()
            return bool(result.rowcount)
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def renew_dispatch_delivery(
        self,
        *,
        run_id: str,
        lease_token: str,
        lease_seconds: float = 60.0,
    ) -> bool:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return False
        now = datetime.utcnow()
        session = await self._session()
        try:
            result = await session.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_uuid,
                    AgentRun.dispatch_status == "claimed",
                    AgentRun.dispatch_lease_token == lease_token,
                )
                .values(
                    dispatch_lease_expires_at=now
                    + timedelta(seconds=max(1.0, lease_seconds)),
                    dispatch_updated_at=now,
                )
            )
            await session.commit()
            return bool(result.rowcount)
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def release_dispatch_delivery(
        self,
        *,
        run_id: str,
        lease_token: str,
    ) -> bool:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return False
        session = await self._session()
        try:
            result = await session.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_uuid,
                    AgentRun.dispatch_status == "claimed",
                    AgentRun.dispatch_lease_token == lease_token,
                )
                .values(
                    dispatch_status="pending",
                    dispatch_lease_owner=None,
                    dispatch_lease_token=None,
                    dispatch_lease_expires_at=None,
                    dispatch_updated_at=datetime.utcnow(),
                )
            )
            await session.commit()
            return bool(result.rowcount)
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


    async def update_runtime_route(
        self,
        run_id: str | None,
        *,
        provider: str | None,
        model: str | None,
        route_source: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Dict[str, Any] | None:
        """Correct the route used by a live run without changing its lifecycle.

        The initial ``run.started`` event is emitted before a session-aware
        client can be materialized, so its provider/model may describe the
        process-wide client rather than the target that actually generated the
        response.  This small metadata-only update deliberately does not call
        ``_append_event``: route correction is not a second lifecycle event.
        """

        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return None

        normalized_provider = str(provider or "").strip().lower()
        normalized_model = str(model or "").strip()
        if (
            normalized_model.casefold() == "default"
            and normalized_provider not in _CLI_DEFAULT_MODEL_ALIAS_PROVIDERS
        ):
            normalized_model = ""
        normalized_route_source = str(route_source or "").strip()
        normalized_effort = str(reasoning_effort or "").strip()

        session = await self._session()
        try:
            run = await session.get(AgentRun, run_uuid)
            if run is None:
                return None
            if str(run.status or "").casefold() in RUN_TERMINAL_STATUSES:
                # Route correction is best-effort live-run metadata only.
                # A delayed update must never rewrite a terminal historical
                # run after cancellation or completion.
                return None

            metadata = (
                dict(run.run_metadata)
                if isinstance(run.run_metadata, dict)
                else {}
            )
            route_resolved = bool(normalized_provider and normalized_model)
            resolved_source = (
                (normalized_route_source or "runtime_main")
                if route_resolved
                else "pending"
            )
            run.provider = normalized_provider if route_resolved else None
            run.model = normalized_model if route_resolved else None
            metadata["route"] = {
                "provider": run.provider,
                "model": run.model,
                "route_source": resolved_source,
                "resolution": "resolved" if route_resolved else "pending",
            }
            metadata["route_source"] = resolved_source
            metadata["route_resolution"] = (
                "resolved" if route_resolved else "pending"
            )
            if normalized_effort:
                metadata["reasoning_effort"] = normalized_effort
            run.run_metadata = _safe_audit_metadata(
                metadata,

            )
            run.updated_at = datetime.utcnow()

            await session.commit()
            await session.refresh(run)
            return run.to_dict()
        except Exception:
            await session.rollback()
            logger.warning(
                "Failed to update runtime route for agent run: %s",
                run_id,
                exc_info=True,
            )
            return None
        finally:
            await session.close()


    async def get_run(
        self,
        run_id: str,
        *,
        include_events: bool = False,
        include_tool_calls: bool = False,
        include_timeline: bool = False,
    ) -> Dict[str, Any] | None:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return None

        session = await self._session()
        try:
            options = []
            if include_events or include_timeline:
                options.append(selectinload(AgentRun.events))
            if include_tool_calls or include_timeline:
                options.append(selectinload(AgentRun.tool_calls))
            stmt = select(AgentRun).where(AgentRun.id == run_uuid)
            if options:
                stmt = stmt.options(*options)
            result = await session.execute(stmt)
            run = result.scalars().first()
            if not run:
                return None
            payload = _sanitize_serialized_agent_run(
                run.to_dict(
                    include_events=include_events,
                    include_tool_calls=include_tool_calls,
                )
            )
            if include_timeline:
                resource_mutations = build_agent_resource_mutations(
                    run.tool_calls or []
                )
                payload["resource_mutations"] = [
                    _redact_sensitive_tool_data(item)
                    for item in resource_mutations
                    if isinstance(item, dict)
                ]
                timeline = build_agent_run_timeline(run)
                payload["timeline"] = [
                    _redact_sensitive_tool_data(item)
                    for item in timeline
                    if isinstance(item, dict)
                ]
            elif include_tool_calls:
                resource_mutations = build_agent_resource_mutations(
                    run.tool_calls or []
                )
                payload["resource_mutations"] = [
                    _redact_sensitive_tool_data(item)
                    for item in resource_mutations
                    if isinstance(item, dict)
                ]
            return payload
        finally:
            await session.close()

    async def list_runs(
        self,
        *,
        session_id: str | None = None,
        project_id: str | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[Dict[str, Any]]:
        safe_limit = min(max(int(limit or 50), 1), 200)
        # AoiDots inference telemetry is projected by its dedicated timeline,
        # not as an interactive or autonomous Agent Run.
        stmt = select(AgentRun).where(AgentRun.run_type != "aoidots_inference")
        filters = []
        session_uuid = parse_uuid(session_id)
        project_uuid = parse_uuid(project_id)
        agent_uuid = parse_uuid(agent_id)
        task_uuid = parse_uuid(task_id)
        if session_id and session_uuid is None:
            return []
        if project_id and project_uuid is None:
            return []
        if agent_id and agent_uuid is None:
            return []
        if task_id and task_uuid is None:
            return []
        if session_uuid:
            filters.append(AgentRun.session_id == session_uuid)
        if project_uuid:
            filters.append(AgentRun.project_id == project_uuid)
        if agent_uuid:
            filters.append(AgentRun.agent_id == agent_uuid)
        if task_uuid:
            filters.append(AgentRun.task_id == task_uuid)
        if status:
            filters.append(AgentRun.status == str(status))
        if filters:
            stmt = stmt.where(*filters)
        stmt = stmt.order_by(desc(AgentRun.created_at)).limit(safe_limit)

        session = await self._session()
        try:
            result = await session.execute(stmt)
            return [
                _sanitize_serialized_agent_run(run.to_dict())
                for run in result.scalars().all()
            ]
        finally:
            await session.close()

    @staticmethod
    def activity_run_projection(run: Mapping[str, Any]) -> dict[str, Any]:
        """Project one run without conversation/prompt/event bodies."""

        fields = (
            "id",
            "status",
            "run_type",
            "session_id",
            "project_id",
            "task_id",
            "work_item_id",
            "agent_id",
            "agent_revision_id",
            "created_at",
            "updated_at",
            "started_at",
            "ended_at",
            "error",
        )
        projected = {key: run.get(key) for key in fields if key in run}
        for key in ("created_at", "updated_at", "started_at", "ended_at"):
            if key in projected:
                projected[key] = _activity_timestamp(projected[key])
        manifest = run.get("execution_manifest") or run.get("resolved_execution_manifest")
        if isinstance(manifest, Mapping):
            projected_manifest = {
                key: manifest.get(key)
                for key in (
                    "schema_version",
                    "agent_id",
                    "agent_revision_id",
                    "agent_revision_version",
                    "source",
                    "run_scope_hash",
                    "authority_hash",
                    "route_snapshot",
                )
                if manifest.get(key) not in (None, "")
            }
            if projected_manifest:
                projected["execution_manifest"] = projected_manifest
        result = run.get("result")
        if isinstance(result, Mapping):
            refs: list[dict[str, Any]] = []
            for key in ("resource_refs", "resources", "artifacts", "artifact_refs", "result_refs"):
                values = result.get(key)
                if isinstance(values, Mapping):
                    values = [values]
                if not isinstance(values, (list, tuple)):
                    continue
                for item in list(values)[:32]:
                    if isinstance(item, Mapping):
                        ref = {}
                        for name in (
                            "id", "resource_id", "artifact_id", "ref_id",
                            "kind", "type", "hash", "resource_hash",
                            "artifact_hash", "ref_hash",
                        ):
                            if item.get(name) in (None, ""):
                                continue
                            text_value = str(item[name]).strip()
                            if (
                                not text_value
                                or len(text_value) > 255
                                or "://" in text_value
                                or "\\" in text_value
                                or text_value.startswith(("/", "~"))
                            ):
                                continue
                            ref[name] = text_value
                        if ref:
                            refs.append(ref)
                if len(refs) >= 64:
                    break
            if refs:
                projected["resource_refs"] = refs[:64]
        return projected

    async def list_agent_activity(
        self,
        agent_id: str,
        *,
        user_id: str | None = None,
        user_role: str | None = None,
        session_acl: Any | None = None,
        project_acl: Any | None = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Return a bounded, ACL-filtered Agent activity projection.

        This helper is intended for Agent memory/tool context.  It deliberately
        excludes objective text, event text, transcripts, and tool arguments;
        only identity, lifecycle, scope and safe resource references are
        projected.  ``session_acl``/``project_acl`` are trusted server-side
        predicates and are applied per row, so an Agent grant never becomes a
        private conversation grant.
        """

        agent_uuid = parse_uuid(agent_id)
        if agent_uuid is None:
            return {"agent_id": str(agent_id), "runs": [], "work_items": [], "resource_refs": []}
        safe_limit = min(max(int(limit or 50), 1), 200)

        async def _allowed(predicate: Any, value: str, *, label: str) -> bool:
            if predicate is None:
                return True
            try:
                result = predicate(value, user_id=user_id, user_role=user_role)
            except TypeError:
                try:
                    result = predicate(value, user_id)
                except TypeError:
                    result = predicate(value)
            result = await result if inspect.isawaitable(result) else result
            return bool(result)

        def _safe_resource_refs(value: Any) -> list[dict[str, Any]]:
            refs: list[dict[str, Any]] = []
            if not isinstance(value, Mapping):
                return refs
            for key in ("resource_refs", "resources", "artifacts", "artifact_refs", "result_refs"):
                candidate = value.get(key)
                if isinstance(candidate, Mapping):
                    candidate = [candidate]
                if not isinstance(candidate, (list, tuple)):
                    continue
                for item in list(candidate)[:32]:
                    if not isinstance(item, Mapping):
                        continue
                    projected = {}
                    for name in (
                        "id", "resource_id", "artifact_id", "ref_id",
                        "kind", "type", "hash", "resource_hash",
                        "artifact_hash", "ref_hash",
                    ):
                        if item.get(name) in (None, ""):
                            continue
                        text_value = str(item[name]).strip()
                        if (
                            not text_value
                            or len(text_value) > 255
                            or "://" in text_value
                            or "\\" in text_value
                            or text_value.startswith(("/", "~"))
                        ):
                            continue
                        projected[name] = text_value
                    if projected:
                        refs.append(projected)
                if len(refs) >= 64:
                    break
            return refs[:64]

        def _run_projection(run: Mapping[str, Any]) -> dict[str, Any]:
            projected = self.activity_run_projection(run)
            # Keep the helper's local bounded extractor for legacy result
            # shapes that the public projection intentionally treats as empty.
            if "resource_refs" not in projected:
                refs = _safe_resource_refs(run.get("result"))
                if refs:
                    projected["resource_refs"] = refs
            return projected

        db_session = await self._session()
        try:
            now = datetime.utcnow()
            agent = await db_session.get(Agent, agent_uuid)
            if agent is None or str(getattr(agent, "state", "")) != "active":
                return {
                    "agent_id": str(agent_uuid),
                    "runs": [],
                    "work_items": [],
                    "resource_refs": [],
                }
            run_filter = AgentRun.agent_id == agent_uuid
            work_filter = AgentWorkItem.assigned_agent_id == agent_uuid
            run_result = await db_session.execute(
                select(AgentRun)
                .where(run_filter)
                .order_by(desc(AgentRun.created_at))
                .limit(safe_limit)
            )
            runs: list[dict[str, Any]] = []
            refs: list[dict[str, Any]] = []
            for run in run_result.scalars().all():
                session_value = str(run.session_id) if run.session_id else None
                if session_value and user_id is not None and session_acl is None:
                    continue
                if session_value and not await _allowed(session_acl, session_value, label="session"):
                    continue
                if run.project_id:
                    if user_id is not None and project_acl is None:
                        continue
                    grant = await db_session.scalar(
                        select(AgentProjectGrant).where(
                            AgentProjectGrant.agent_id == agent_uuid,
                            AgentProjectGrant.project_id == run.project_id,
                            AgentProjectGrant.state == "active",
                        )
                    )
                    if grant is None or (
                        grant.active_from is not None and grant.active_from > now
                    ) or (
                        grant.active_until is not None and grant.active_until < now
                    ) or not bool((grant.permissions or {}).get("read")):
                        continue
                    if not await _allowed(project_acl, str(run.project_id), label="project"):
                        continue
                projected = _run_projection(_sanitize_serialized_agent_run(run.to_dict()))
                runs.append(projected)
                refs.extend(projected.get("resource_refs") or [])

            work_result = await db_session.execute(
                select(AgentWorkItem)
                .where(work_filter)
                .order_by(desc(AgentWorkItem.updated_at))
                .limit(safe_limit)
            )
            work_items: list[dict[str, Any]] = []
            for item in work_result.scalars().all():
                session_value = getattr(item, "conversation_session_id", None)
                if session_value is None:
                    metadata = getattr(item, "metadata_json", None)
                    session_value = metadata.get("conversation_session_id") if isinstance(metadata, Mapping) else None
                if session_value and user_id is not None and session_acl is None:
                    continue
                if session_value and not await _allowed(session_acl, str(session_value), label="session"):
                    continue
                if item.project_id:
                    if user_id is not None and project_acl is None:
                        continue
                    grant = await db_session.scalar(
                        select(AgentProjectGrant).where(
                            AgentProjectGrant.agent_id == agent_uuid,
                            AgentProjectGrant.project_id == item.project_id,
                            AgentProjectGrant.state == "active",
                        )
                    )
                    if grant is None or (
                        grant.active_from is not None and grant.active_from > now
                    ) or (
                        grant.active_until is not None and grant.active_until < now
                    ) or not bool((grant.permissions or {}).get("read")):
                        continue
                    if not await _allowed(project_acl, str(item.project_id), label="project"):
                        continue
                safe_item = item.to_safe_dict()
                safe_item.pop("metadata", None)
                for key in (
                    "created_at",
                    "updated_at",
                    "started_at",
                    "completed_at",
                    "cancelled_at",
                    "heartbeat_at",
                    "claimed_at",
                    "next_attempt_at",
                ):
                    if key in safe_item:
                        safe_item[key] = _activity_timestamp(safe_item[key])
                safe_item.pop("result_summary", None)
                result_projection = safe_item.pop("result_summary_json", None)
                item_refs = _safe_resource_refs(result_projection)
                if item_refs:
                    safe_item["resource_refs"] = item_refs
                safe_item["conversation_session_id"] = str(session_value) if session_value else None
                work_items.append(safe_item)
                refs.extend(item_refs)
            return {
                "agent_id": str(agent_uuid),
                "runs": runs[:safe_limit],
                "work_items": work_items[:safe_limit],
                "resource_refs": refs[:64],
            }
        finally:
            await db_session.close()

    async def record_event(
        self,
        run_id: str | None,
        event_type: str,
        *,
        status: str | None = None,
        message: str | None = None,
        payload: Dict[str, Any] | None = None,
    ) -> Dict[str, Any] | None:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return None

        session = await self._session()
        try:
            # Lock before checking terminal state. Without this, concurrent
            # complete/fail calls can both observe a queued run and overwrite
            # the first terminal outcome after the event-sequence lock.
            try:
                locked = await session.execute(
                    select(AgentRun)
                    .where(AgentRun.id == run_uuid)
                    .with_for_update()
                )
                run = locked.scalars().first()
            except Exception:
                run = await session.get(AgentRun, run_uuid)
            if not run:
                return None
            raw_payload = payload or {}
            if event_type in {"stream.tool_start", "stream.tool_end"}:
                raw_payload = sanitize_tool_audit_payload(raw_payload)
            safe_payload = _sanitize_context_manifest_fields(
                _redact_sensitive_tool_data(raw_payload)
            )
            if (
                _clean_tool_name(safe_payload.get("tool_name"))
                .casefold()
                == CLOUD_ADVISOR_TOOL_NAME
            ):
                safe_payload = sanitize_cloud_advisor_audit_value(safe_payload)
            safe_message = (
                sanitize_durable_error_text(message)
                if event_type in {"run.failed", "run.cancelled"}
                else message
            )
            event = await self._append_event(
                session,
                run,
                event_type,
                status=status,
                message=safe_message,
                payload=safe_payload,
            )
            usage = _normalized_agent_run_usage(safe_payload.get("usage"))
            usage_key = str(safe_payload.get("usage_key") or "").strip()
            if usage is not None and (
                not usage_key
                or usage_key
                not in set(
                    str(key)
                    for key in (run.run_metadata or {}).get(
                        "_usage_event_keys", []
                    )
                )
            ):
                metadata = dict(run.run_metadata or {})
                metadata["usage"] = _merge_agent_run_usage(
                    metadata.get("usage"),
                    usage,
                )
                if usage_key:
                    usage_keys = [
                        str(key)
                        for key in metadata.get("_usage_event_keys", [])
                        if str(key).strip()
                    ]
                    usage_keys.append(usage_key)
                    metadata["_usage_event_keys"] = usage_keys[-256:]
                run.run_metadata = _safe_audit_metadata(
                    metadata,
                )
            # Interaction requests/resolutions use the existing AgentRun
            # metadata as the restart-visible pending marker.  Resolution and
            # terminal events clear it idempotently; no in-memory Future is
            # persisted or reconstructed.
            if isinstance(safe_payload, dict):
                pending_id = str(
                    safe_payload.get("pending_interaction_id")
                    or ""
                ).strip()
                if pending_id or event_type in {
                    "interaction.resolution",
                    "interaction.resolved",
                    "interaction.cancelled",
                    "interaction.timeout",
                }:
                    metadata = dict(run.run_metadata or {})
                    if pending_id and event_type in {
                        "interaction.requested",
                        "interaction.request",
                        "plan.requested",
                    }:
                        metadata["pending_interaction_id"] = pending_id
                        metadata["pending_interaction_kind"] = str(
                            safe_payload.get("interaction_kind") or ""
                        )
                        metadata["pending_interaction_revision"] = int(
                            safe_payload.get("revision") or 0
                        )
                    elif event_type in {
                        "interaction.resolution",
                        "interaction.resolved",
                        "interaction.cancelled",
                        "interaction.timeout",
                    }:
                        current_pending = str(
                            metadata.get("pending_interaction_id") or ""
                        ).strip()
                        # Do not clear a newer request when a delayed response
                        # for an older interaction arrives.
                        if not pending_id or not current_pending or pending_id == current_pending:
                            metadata.pop("pending_interaction_id", None)
                            metadata.pop("pending_interaction_kind", None)
                            metadata.pop("pending_interaction_revision", None)
                    run.run_metadata = _safe_audit_metadata(
                        metadata,
                    )
            await session.commit()
            return event.to_dict()
        except Exception:
            await session.rollback()
            logger.exception("Failed to record agent run event: %s", run_id)
            return None
        finally:
            await session.close()

    async def mark_running(
        self,
        run_id: str | None,
        *,
        message: str | None = None,
        metadata: Dict[str, Any] | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> Dict[str, Any] | None:
        return await self._set_status(
            run_id,
            "running",
            "run.started",
            message=message or "Agent run started",
            metadata=metadata,
            provider=provider,
            model=model,
            started=True,
        )


    async def reconcile_stale_runs_after_restart(
        self,
        *,
        limit: int = 500,
        reason: str = "Agent run interrupted by process restart",
        before: datetime | None = None,
    ) -> dict[str, Any]:
        """Reconcile interrupted chat runs; Job recovery owns its attempts.

        ``before``: when this process started. The kanban may have started runs of its own since.
        """

        safe_limit = min(max(int(limit or 500), 1), 5000)
        session = await self._session()
        reconciled: list[tuple[str, bool]] = []
        terminalized: list[str] = []
        try:
            result = await session.execute(
                select(AgentRun)
                .where(
                    AgentRun.work_item_id.is_(None),
                    AgentRun.run_type != "aoidots_inference",
                    AgentRun.chat_member_id.is_(None),
                    *((AgentRun.created_at < before,) if before else ()),
                    or_(
                        AgentRun.status == "running",
                        and_(
                            AgentRun.status == "queued",
                            AgentRun.run_type == "chat_turn",
                            AgentRun.job_id.is_(None),
                            or_(
                                AgentRun.dispatch_status.is_(None),
                                AgentRun.dispatch_status.notin_(("pending", "claimed")),
                            ),
                        ),
                    ),
                )
                .order_by(AgentRun.updated_at)
                .limit(safe_limit)
                .with_for_update()
            )
            now = datetime.utcnow()
            safe_reason = sanitize_durable_error_text(reason)
            for run in result.scalars().all():
                if run.status in RUN_TERMINAL_STATUSES:
                    continue
                was_queued = run.status == "queued"
                run_outbox = await session.get(AgentRun, run.id, populate_existing=True, with_for_update=True)
                if (
                    run_outbox is not None
                    and str(getattr(run_outbox, "dispatch_status", "") or "").casefold()
                    == "claimed"
                    and getattr(run_outbox, "dispatch_lease_owner", None)
                    and getattr(run_outbox, "dispatch_lease_token", None)
                    and getattr(run_outbox, "dispatch_lease_expires_at", None) is not None
                    and run_outbox.dispatch_lease_expires_at > now
                ):
                    continue
                metadata = dict(run.run_metadata or {})
                metadata.pop("pending_interaction_id", None)
                metadata.pop("pending_interaction_kind", None)
                metadata.pop("pending_interaction_revision", None)
                metadata["reconciled_after_restart"] = True
                if run.executor_id and not run.failure_class:
                    run.failure_class = "interrupted"
                recovery_state = "not_started" if was_queued else "uncertain"
                metadata["restart_recovery_state"] = recovery_state
                run.run_metadata = _safe_audit_metadata(
                    metadata,
                )
                await self._append_event(
                    session, run, "run.reconciled_after_restart", status=run.status,
                    message=safe_reason, payload={"restart_recovery_state": recovery_state},
                )
                reconciled.append((str(run.id), was_queued))

            await session.commit()
            for run_id, was_queued in reconciled:
                terminal = await self.fail_run(
                    run_id,
                    "Agent run was never started before process restart" if was_queued else safe_reason,
                    result={
                        "source": "agent_run_restart_reconcile",
                        "safe_error_code": "agent_run_restart_never_started" if was_queued else "agent_run_restart_uncertain",
                        "reconciled_after_restart": True,
                    },
                    metadata={
                        "reconciled_after_restart": True,
                        "restart_recovery_state": "not_started" if was_queued else "uncertain",
                    },
                )
                if terminal is not None:
                    terminalized.append(run_id)
            return {
                "reconciled_run_ids": [run_id for run_id, _ in reconciled],
                "reconciled": len(reconciled),
                "terminalized_run_ids": terminalized,
                "terminalized": len(terminalized),
            }
        except Exception:
            await session.rollback()
            logger.warning("Failed to reconcile stale AgentRuns after restart", exc_info=True)
            return {
                "reconciled_run_ids": [],
                "reconciled": 0,
                "terminalized_run_ids": [],
                "terminalized": 0,
            }
        finally:
            await session.close()

    async def complete_run(
        self,
        run_id: str | None,
        *,
        result: Dict[str, Any] | None = None,
        message: str | None = None,
        metadata: Dict[str, Any] | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> Dict[str, Any] | None:
        return await self._set_status(
            run_id,
            "succeeded",
            "run.succeeded",
            message=message or "Agent run completed",
            result=result,
            metadata=metadata,
            provider=provider,
            model=model,
            ended=True,
        )



    async def fail_run(
        self,
        run_id: str | None,
        error: str,
        *,
        result: Dict[str, Any] | None = None,
        status: str = "failed",
        metadata: Dict[str, Any] | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> Dict[str, Any] | None:
        safe_status = (
            status
            if status in {"failed", "cancelled", "awaiting_approval"}
            else "failed"
        )
        event_type = (
            "run.cancelled"
            if safe_status == "cancelled"
            else "run.awaiting_approval"
            if safe_status == "awaiting_approval"
            else "run.failed"
        )
        ended = safe_status in {"failed", "cancelled"}
        return await self._set_status(
            run_id,
            safe_status,
            event_type,
            message=error,
            result=result,
            metadata=metadata,
            provider=provider,
            model=model,
            error=error,
            ended=ended,
        )

    async def cancel_run(
        self,
        run_id: str | None,
        *,
        message: str | None = None,
    ) -> Dict[str, Any] | None:
        return await self.fail_run(
            run_id,
            message or "Agent run cancelled",
            status="cancelled",
        )

    async def finalize_cancelled_chat_turn(
        self,
        run_id: str | None,
        *,
        message: str = "Conversation generation stopped by user",
    ) -> Dict[str, Any] | None:
        """Persist the partial assistant output and cancelled run exactly once."""

        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return None

        session = await self._session()
        try:
            # Discover only the binding: loading an ORM run before waiting for
            # the conversation lock would leave its status/result stale in the
            # identity map when a concurrent terminal transition wins.
            session_uuid = await session.scalar(
                select(AgentRun.session_id).where(
                    AgentRun.id == run_uuid,
                    AgentRun.run_type == "chat_turn",
                )
            )
            if session_uuid is None:
                return None

            conversation_result = await session.execute(
                select(ConversationSession)
                .where(
                    ConversationSession.id == session_uuid,
                    ConversationSession.deleted_at.is_(None),
                )
                .with_for_update()
            )
            conversation = conversation_result.scalars().first()
            if conversation is None:
                return None

            run_result = await session.execute(
                select(AgentRun)
                .where(AgentRun.id == run_uuid)
                .with_for_update()
            )
            run = run_result.scalars().first()
            if run is None:
                return None

            if run.status in {"succeeded", "failed"}:
                return None

            current_result = dict(run.result or {})
            existing_message_id = parse_uuid(
                current_result.get("assistant_message_id")
            )
            if existing_message_id is not None:
                existing_message = await session.get(
                    ConversationMessage,
                    existing_message_id,
                    with_for_update=True,
                    populate_existing=True,
                )
                if existing_message is not None:
                    if run.status == "cancelled":
                        existing_metadata = dict(
                            existing_message.message_metadata or {}
                        )
                        existing_metadata.update(
                            {
                                "agent_run_id": str(run.id),
                                "generation_status": "cancelled",
                                "partial": True,
                                "finish_reason": "user_stop",
                            }
                        )
                        existing_message.message_metadata = _jsonable(
                            existing_metadata
                        )
                        await session.commit()
                        await session.refresh(existing_message)
                    return existing_message.to_dict()

            existing_result = await session.execute(
                select(ConversationMessage)
                .where(
                    ConversationMessage.session_id == session_uuid,
                    ConversationMessage.role == "assistant",
                    ConversationMessage.message_metadata[
                        "agent_run_id"
                    ].as_string()
                    == str(run.id),
                )
                .order_by(
                    desc(ConversationMessage.created_at),
                    desc(ConversationMessage.id),
                )
                .limit(1)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            existing_message = existing_result.scalars().first()
            if existing_message is not None:
                if run.status == "cancelled":
                    existing_metadata = dict(
                        existing_message.message_metadata or {}
                    )
                    existing_metadata.update(
                        {
                            "agent_run_id": str(run.id),
                            "generation_status": "cancelled",
                            "partial": True,
                            "finish_reason": "user_stop",
                        }
                    )
                    existing_message.message_metadata = _jsonable(
                        existing_metadata
                    )
                current_result["assistant_message_id"] = str(existing_message.id)
                run.result = _jsonable(current_result)
                await session.commit()
                await session.refresh(existing_message)
                return existing_message.to_dict()

            events_result = await session.execute(
                select(AgentRunEvent)
                .where(AgentRunEvent.run_id == run.id)
                .order_by(AgentRunEvent.sequence)
            )
            snapshot = fold_cancelled_chat_snapshot(
                list(events_result.scalars().all())
            )

            from ..memory.conversation_repository import ConversationRepository

            repository = ConversationRepository(session)
            await repository._ensure_linear_parent_links(
                session,
                str(session_uuid),
            )
            parent_message_id = run.trigger_message_id
            message_is_active = True
            if parent_message_id is not None:
                trigger_message = await session.get(
                    ConversationMessage,
                    parent_message_id,
                )
                if (
                    trigger_message is None
                    or trigger_message.session_id != session_uuid
                ):
                    parent_message_id = None
                else:
                    message_is_active = bool(
                        trigger_message.is_active_branch is not False
                    )
            if parent_message_id is None:
                parent = await repository._latest_active_message(
                    session,
                    str(session_uuid),
                )
                parent_message_id = parent.id if parent else None
            branch_index = await repository._count_branch_siblings(
                session,
                str(session_uuid),
                str(parent_message_id) if parent_message_id else None,
            )

            now = datetime.utcnow()
            safe_cancel_message = sanitize_durable_error_text(message)
            safe_snapshot_content = sanitize_assistant_display_text(
                snapshot["content"]
            )
            assistant_message_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"aoitalk:cancelled-agent-run:{run.id}",
            )
            metadata: dict[str, Any] = {
                "agent_run_id": str(run.id),
                "generation_status": "cancelled",
                "partial": True,
                "finish_reason": "user_stop",
            }
            if snapshot["tool_results"]:
                metadata["tool_results"] = snapshot["tool_results"]
            if snapshot["stream_start_sequence"] is not None:
                metadata["stream_start_sequence"] = snapshot[
                    "stream_start_sequence"
                ]
            if snapshot["last_stream_token_sequence"] is not None:
                metadata["last_stream_token_sequence"] = snapshot[
                    "last_stream_token_sequence"
                ]

            assistant_message = ConversationMessage(
                id=assistant_message_id,
                session_id=session_uuid,
                role="assistant",
                content=safe_snapshot_content,
                parent_message_id=parent_message_id,
                branch_index=branch_index,
                is_active_branch=message_is_active,
                message_metadata=_jsonable(metadata),
                sender_type="assistant",
                created_at=now,
                updated_at=now,
            )
            session.add(assistant_message)

            if run.status not in {"succeeded", "failed", "cancelled"}:
                run.status = "cancelled"
                run.error = safe_cancel_message
                run.ended_at = now
                await self._append_event(
                    session,
                    run,
                    "run.cancelled",
                    status="cancelled",
                    message=safe_cancel_message,
                    payload={},
                )
            elif run.status == "cancelled" and run.ended_at is None:
                run.ended_at = now

            current_result.update(
                {
                    "assistant_message_id": str(assistant_message_id),
                    "assistant_response": safe_snapshot_content,
                    "partial": True,
                    "finish_reason": "user_stop",
                }
            )
            run.result = _jsonable(current_result)
            run.updated_at = now
            await session.execute(
                update(ConversationSession)
                .where(ConversationSession.id == session_uuid)
                .values(
                    message_count=ConversationSession.message_count + 1,
                    last_activity=_monotonic_activity(now),
                    development_status="waiting_for_user",
                )
            )
            await session.commit()
            await session.refresh(assistant_message)
            return assistant_message.to_dict()
        except IntegrityError:
            await session.rollback()
            existing_session = await self._session()
            try:
                existing_message = await existing_session.get(
                    ConversationMessage,
                    uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"aoitalk:cancelled-agent-run:{run_uuid}",
                    ),
                )
                if existing_message is None:
                    raise RuntimeError(
                        "Cancelled chat turn persistence conflicted "
                        "without a recoverable message"
                    )
                return existing_message.to_dict()
            finally:
                await existing_session.close()
        except Exception:
            await session.rollback()
            logger.exception(
                "Failed to finalize cancelled chat turn: %s",
                run_id,
            )
            raise
        finally:
            await session.close()

    async def record_tool_call(
        self,
        run_id: str | None,
        *,
        tool_name: str,
        arguments: Dict[str, Any] | None = None,
        result: Any = None,
        success: bool = False,
        mutation_confirmed: bool = False,
        tool_call_id: str | None = None,
        event_id: str | None = None,
        metadata: Dict[str, Any] | None = None,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        duration_ms: int | None = None,
    ) -> Dict[str, Any] | None:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None or not tool_name:
            return None
        normalized_tool_call_id = _safe_audit_correlation(tool_call_id)

        session = await self._session()
        try:
            run = await session.get(AgentRun, run_uuid)
            if not run:
                return None
            now = datetime.utcnow()
            raw_arguments = arguments or {}
            raw_result = result
            durable_result = _durable_tool_result(tool_name, raw_result)
            # Cloud Advisor is a parent-owned advisory capability even when
            # its canonical tool is invoked from an ordinary ``chat_turn``.
            # The run type is not a sufficient write-boundary signal: generic
            # chat runs may call ``consult_cloud_advisor`` and must never
            # persist the advisory body or query in ``AgentRunToolCall``.
            cloud_advisor_tool = (
                _clean_tool_name(tool_name).casefold()
                in _CLOUD_EGRESS_TOOL_NAMES
            )
            if cloud_advisor_tool:
                durable_result = sanitize_cloud_advisor_audit_value(
                    raw_result
                )
            operations_tool = _is_operations_tool_name(tool_name)
            safe_arguments = _safe_audit_arguments(raw_arguments)
            if operations_tool:
                # Apply the field-aware Operations projection after generic
                # secret redaction so its explicit body marker remains
                # visible while ordinary values such as ``tokenizer`` stay
                # intact.
                safe_arguments = _redact_operations_value(
                    safe_arguments,
                    tool_name=_clean_tool_name(tool_name),
                )
            if cloud_advisor_tool:
                safe_arguments = sanitize_cloud_advisor_audit_value(
                    raw_arguments
                )
            safe_result = (
                None if durable_result is None else _safe_audit_result(durable_result)
            )
            if operations_tool and isinstance(safe_result, str):
                safe_result = _redact_operations_json_arguments(
                    safe_result,
                    tool_name=_clean_tool_name(tool_name),
                )
            effective_mutation_confirmed = _mutation_confirmation_for_tool(
                tool_name,
                mutation_confirmed,
                success,
            )
            raw_metadata = metadata or {}
            safe_metadata, metadata_ok = _safe_audit_redact(raw_metadata)
            if metadata_ok and isinstance(safe_metadata, dict):
                safe_metadata = _redact_sensitive_tool_data(
                    safe_metadata,
                    tool_name=tool_name,
                )
            if not metadata_ok or not isinstance(safe_metadata, dict):
                safe_metadata = {"_redacted": AUDIT_REDACTION_FAILED_MARKER}
            if cloud_advisor_tool:
                safe_metadata = sanitize_cloud_advisor_audit_value(raw_metadata)
            if isinstance(safe_metadata, dict):
                supplied_intent_digest = (
                    str(raw_metadata.get("arguments_digest") or "").strip().lower()
                    if isinstance(raw_metadata, dict)
                    else ""
                )
                safe_metadata["arguments_digest"] = (
                    supplied_intent_digest
                    if _is_audit_digest(supplied_intent_digest)
                    else canonical_audit_digest(raw_arguments)
                )
            # Serialize writers of this Run before touching its audit rows: the
            # event sequence below already needs this lock, and taking it first
            # keeps the lock order (Run row, then rows referencing it) the same
            # for concurrent tool calls of one Run.
            await self._lock_run_row(session, run.id)
            tool_call_values = {
                "id": uuid.uuid4(),
                "run_id": run.id,
                "event_id": parse_uuid(event_id),
                "tool_name": str(tool_name),
                "tool_call_id": normalized_tool_call_id,
                "arguments": safe_arguments,
                "result": safe_result,
                "success": bool(success),
                "mutation_confirmed": effective_mutation_confirmed,
                "result_metadata": safe_metadata,
                "started_at": started_at,
                "ended_at": ended_at,
                "duration_ms": duration_ms,
                "created_at": now,
            }
            recorded_tool_call_id = normalized_tool_call_id
            if not await _insert_tool_call_if_absent(session, tool_call_values):
                # (run_id, tool_call_id) is already recorded. The first writer's
                # row is the audit record: a repeated observation of the same
                # call (for example the terminal flush after the live stream
                # callback) is collapsed into it without writing again.
                existing = (
                    await session.execute(
                        select(AgentRunToolCall)
                        .where(
                            AgentRunToolCall.run_id == run_uuid,
                            AgentRunToolCall.tool_call_id == normalized_tool_call_id,
                        )
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                if existing is None:
                    raise RuntimeError("agent run tool call vanished after conflict")
                stored_metadata = (
                    existing.result_metadata
                    if isinstance(existing.result_metadata, dict)
                    else {}
                )
                same_call = str(existing.tool_name or "") == str(
                    tool_name
                ) and stored_metadata.get("arguments_digest") == safe_metadata.get(
                    "arguments_digest"
                )
                if same_call:
                    return existing.to_dict()
                # Provider IDs can recur for a different invocation. Keep its
                # audit row without violating the run/id unique index, and
                # retain a safe correlation to the source ID.
                audit_metadata = dict(safe_metadata)
                source_id = _safe_audit_correlation(normalized_tool_call_id)
                audit_metadata["provider_tool_call_id"] = source_id
                prior_rows = await session.execute(
                    select(AgentRunToolCall).where(
                        AgentRunToolCall.run_id == run_uuid,
                        AgentRunToolCall.tool_call_id.is_(None),
                        AgentRunToolCall.tool_name == str(tool_name),
                    )
                )
                for prior in prior_rows.scalars().all():
                    prior_metadata = (
                        prior.result_metadata
                        if isinstance(prior.result_metadata, dict)
                        else {}
                    )
                    if prior_metadata.get(
                        "provider_tool_call_id"
                    ) == source_id and prior_metadata.get(
                        "arguments_digest"
                    ) == safe_metadata.get("arguments_digest"):
                        return prior.to_dict()
                tool_call_values = {
                    **tool_call_values,
                    "id": uuid.uuid4(),
                    "tool_call_id": None,
                    "result_metadata": audit_metadata,
                }
                recorded_tool_call_id = None
                # A NULL tool_call_id is repeatable, so this insert cannot conflict.
                await _insert_tool_call_if_absent(session, tool_call_values)
            await self._append_event(
                session,
                run,
                "tool.end" if success else "tool.failed",
                status="succeeded" if success else "failed",
                message=str(tool_name),
                payload={
                    "tool_name": tool_name,
                    "tool_call_id": recorded_tool_call_id,
                    "success": bool(success),
                    "mutation_confirmed": effective_mutation_confirmed,
                },
            )
            await session.commit()
            stored = await session.get(
                AgentRunToolCall,
                tool_call_values["id"],
                populate_existing=True,
            )
            return stored.to_dict() if stored is not None else None
        except Exception:
            await session.rollback()
            logger.exception("Failed to record agent run tool call: %s", run_id)
            return None
        finally:
            await session.close()

    async def _set_status(
        self,
        run_id: str | None,
        status: str,
        event_type: str,
        **kwargs: Any,
    ) -> Dict[str, Any] | None:
        """Update a Run status, retrying when the transaction loses a deadlock."""

        for attempt in range(1, _RUN_STATUS_DEADLOCK_ATTEMPTS + 1):
            try:
                updated = await self._set_status_once(run_id, status, event_type, **kwargs)
                _remember_terminal_run_status(updated)
                return updated
            except _RunStatusDeadlock:
                if attempt >= _RUN_STATUS_DEADLOCK_ATTEMPTS:
                    logger.error(
                        "Agent run status update kept losing database deadlocks: %s",
                        run_id,
                    )
                    return None
                await asyncio.sleep(0.05 * attempt + random.random() * 0.1)
        return None

    async def _set_status_once(
        self,
        run_id: str | None,
        status: str,
        event_type: str,
        *,
        message: str | None = None,
        metadata: Dict[str, Any] | None = None,
        provider: str | None = None,
        model: str | None = None,
        result: Dict[str, Any] | None = None,
        error: str | None = None,
        started: bool = False,
        ended: bool = False,
    ) -> Dict[str, Any] | None:
        run_uuid = parse_uuid(run_id)
        if run_uuid is None:
            return None

        status_lock = _status_lock(run_uuid)
        await status_lock.acquire()
        try:
            session = await self._session()
        except BaseException:
            # session 取得中の例外・キャンセルでも同一 Run の後続更新を塞がない。
            _release_status_lock(run_uuid, status_lock)
            raise
        try:
            if ended:
                # Cancellation persistence and conversation writers lock the
                # conversation before the run. Terminal failure updates also
                # touch the conversation below, so take the same locks in the
                # same order instead of forming Run -> Session -> Run cycles.
                session_uuid = await session.scalar(
                    select(AgentRun.session_id).where(AgentRun.id == run_uuid)
                )
                if session_uuid is not None:
                    await session.execute(
                        select(ConversationSession.id)
                        .where(ConversationSession.id == session_uuid)
                        .with_for_update()
                    )
            # A duplicate mark_running after the durable start event is an
            # idempotent metadata refresh. Avoid a second SELECT/FOR UPDATE or
            # lifecycle event; the process-local status lock already fences
            # concurrent callers in this service.
            if started and status == "running":
                existing = await session.get(AgentRun, run_uuid)
                if existing is not None and existing.status == "running" and existing.started_at is not None:
                    if provider:
                        existing.provider = provider
                    if model:
                        existing.model = model
                    if metadata:
                        merged_metadata = dict(existing.run_metadata or {})
                        merged_metadata.update(
                            _safe_audit_metadata(metadata)
                        )
                        existing.run_metadata = merged_metadata
                    await session.commit()
                    await session.refresh(existing)
                    return existing.to_dict()
            try:
                locked = await session.execute(
                    select(AgentRun)
                    .where(AgentRun.id == run_uuid)
                    .with_for_update()
                    # mark_running may have loaded queued before a concurrent
                    # cancellation won. Refresh that identity-map instance
                    # under the lock so terminal state cannot be resurrected.
                    .execution_options(populate_existing=True)
                )
                run = locked.scalars().first()
            except Exception:
                run = await session.get(AgentRun, run_uuid)
            if not run:
                return None
            safe_error = (
                sanitize_durable_error_text(error)
                if error is not None
                else ""
            )
            safe_status_message = (
                sanitize_durable_error_text(message)
                if event_type
                in {"run.failed", "run.cancelled", "run.awaiting_approval"}
                else message
            )
            already_started = bool(started and run.started_at is not None)
            if run.status in RUN_TERMINAL_STATUSES:
                if run.status != status:
                    # Preserve an audit trail for a conflicting terminal
                    # mutation, but never mutate terminal state twice.
                    await self._append_event(
                        session,
                        run,
                        f"{event_type}.ignored",
                        status=run.status,
                        message=safe_status_message,
                        payload={
                            "attempted_status": status,
                            "current_status": run.status,
                        },
                    )
                # Same-status retries are idempotent and must not append a
                # duplicate terminal event or rewrite ended_at/result.
                await session.commit()
                await session.refresh(run)
                return run.to_dict()
            native_count = 0
            if ended:
                raw_budget = result.get("run_budget") if isinstance(result, dict) else None
                snapshot = raw_budget.get("native_mcp_tool_call_count") if isinstance(raw_budget, dict) else None
                if isinstance(raw_budget, dict) and "native_mcp_tool_call_count" in raw_budget:
                    native_count = snapshot if type(snapshot) is int and snapshot >= 0 else 0
                else:
                    tool_metadata = await session.execute(
                        select(AgentRunToolCall.result_metadata).where(
                            AgentRunToolCall.run_id == run_uuid
                        )
                    )
                    native_count = sum(
                        1 for item in tool_metadata.scalars().all()
                        if isinstance(item, dict) and item.get("source") == "native_mcp_usage"
                    )
                if native_count and isinstance(raw_budget, dict):
                    limit = raw_budget.get("tool_call_limit")
                    total = int(raw_budget.get("tool_call_count") or 0) + native_count
                    if isinstance(limit, int) and not isinstance(limit, bool) and total > limit and status == "succeeded":
                        status, event_type = "failed", "run.failed"
                        error = safe_error = safe_status_message = "run_budget_exceeded:tool_calls"
            now = datetime.utcnow()
            if ended and status in RUN_TERMINAL_STATUSES:
                # SQLite does not provide row-level FOR UPDATE semantics and
                # multiple processes can still race after the read. Claim
                # the first terminal transition with a compare-and-set
                # update; only its winner may append the terminal event.
                terminal_claim = await session.execute(
                    update(AgentRun)
                    .where(
                        AgentRun.id == run_uuid,
                        ~AgentRun.status.in_(tuple(RUN_TERMINAL_STATUSES)),
                    )
                    .values(status=status, updated_at=now)
                )
                if int(getattr(terminal_claim, "rowcount", 0) or 0) != 1:
                    await session.rollback()
                    winner = await session.get(AgentRun, run_uuid)
                    return winner.to_dict() if winner is not None else None
            run.status = status
            run.updated_at = now
            if started and run.started_at is None:
                run.started_at = now
            if ended:
                run.ended_at = now
                if run.app_id:
                    try:
                        from .app_git_service import AppGitService

                        git = AppGitService()
                        status_snapshot = git.status(run.app_id)
                        if not status_snapshot.get("clean"):
                            run.result_revision = git.checkpoint(
                                run.app_id,
                                f"Agent Run {run.id} 完了時 checkpoint",
                                actor=str(run.user_id) if run.user_id else None,
                            )
                        else:
                            run.result_revision = status_snapshot.get("revision")
                    except Exception:
                        logger.warning("Failed to record App result revision for run %s", run.id)
            if provider:
                run.provider = provider
            if model:
                run.model = model
            if error is not None:
                run.error = safe_error
            safe_result = (
                _sanitize_context_manifest_fields(
                    _redact_sensitive_tool_data(result)
                )
                if result is not None
                else None
            )
            if isinstance(safe_result, dict) and "assistant_response" in safe_result:
                safe_result["assistant_response"] = sanitize_assistant_display_text(
                    safe_result.get("assistant_response")
                )
            if native_count:
                safe_result = dict(safe_result) if isinstance(safe_result, dict) else {}
                budget = dict(safe_result.get("run_budget") or {})
                budget["tool_call_count"] = int(budget.get("tool_call_count") or 0) + native_count
                safe_result["run_budget"] = budget
            if safe_result is not None:
                run.result = _jsonable(safe_result)
            if metadata:
                current = dict(run.run_metadata or {})
                current.update(metadata)
                run.run_metadata = _safe_audit_metadata(
                    current,
                )
            if not already_started:
                event_payload = (
                    {"result": _jsonable(safe_result)}
                    if safe_result is not None
                    else {}
                )
                event_payload["run_id"] = str(run.id)
                await self._append_event(
                    session,
                    run,
                    event_type,
                    status=status,
                    message=safe_status_message,
                    payload=event_payload,
                )
            if ended and status in {"failed", "cancelled"} and run.session_id:
                # 失敗・中断時は assistant message が保存されないことがあるため、
                # ここで進行中表示を解除しないとサイドバーが回り続ける。
                await session.execute(
                    update(ConversationSession)
                    .where(
                        ConversationSession.id == run.session_id,
                        ConversationSession.development_status == "working",
                    )
                    .values(development_status="waiting_for_user")
                )
            await session.commit()
            await session.refresh(run)
            return run.to_dict()
        except Exception as exc:
            await session.rollback()
            if is_database_deadlock(exc):
                logger.warning("Agent run status update lost a database deadlock: %s", run_id)
                raise _RunStatusDeadlock() from exc
            logger.exception("Failed to update agent run status: %s", run_id)
            return None
        finally:
            try:
                await session.close()
            finally:
                # close の例外・キャンセルでも同一 Run の status lock を残さない。
                _release_status_lock(run_uuid, status_lock)

    @staticmethod
    async def _lock_run_row(session: AsyncSession, run_id: uuid.UUID) -> None:
        lock_result = await session.execute(
            select(AgentRun.id)
            .where(AgentRun.id == run_id)
            .with_for_update(),
            execution_options={"autoflush": False},
        )
        if lock_result.scalar_one_or_none() is None:
            raise RuntimeError("agent run disappeared while allocating event sequence")

    async def _append_event(
        self,
        session: AsyncSession,
        run: AgentRun,
        event_type: str,
        *,
        status: str | None = None,
        message: str | None = None,
        payload: Dict[str, Any] | None = None,
    ) -> AgentRunEvent:
        await self._lock_run_row(session, run.id)
        result = await session.execute(
            select(func.max(AgentRunEvent.sequence)).where(
                AgentRunEvent.run_id == run.id
            )
        )
        # Production sessions disable autoflush. Earlier events in this same
        # transaction are therefore not included in the database maximum.
        pending_sequence = max(
            (
                int(event.sequence or 0)
                for event in session.new
                if isinstance(event, AgentRunEvent) and event.run_id == run.id
            ),
            default=0,
        )
        sequence = max(int(result.scalar() or 0), pending_sequence) + 1
        now = datetime.utcnow()
        safe_payload = _redact_sensitive_tool_data(payload or {})
        safe_message = message
        event_tool_name = (
            _clean_tool_name(safe_payload.get("tool_name"))
            if isinstance(safe_payload, dict)
            else ""
        )
        event_type_text = str(event_type or "").strip().casefold()
        message_is_cloud_advisor = (
            str(message or "").strip().casefold()
            == CLOUD_ADVISOR_TOOL_NAME
        )
        if (
            event_tool_name.casefold() == CLOUD_ADVISOR_TOOL_NAME
            or message_is_cloud_advisor
            or "cloud_advisor" in event_type_text
        ):
            safe_payload = sanitize_cloud_advisor_audit_value(safe_payload)
            safe_message = CLOUD_ADVISOR_CONTENT_REDACTED_MARKER
        event = AgentRunEvent(
            run_id=run.id,
            sequence=sequence,
            event_type=event_type,
            status=status,
            message=safe_message,
            # This is the final durable event boundary; re-apply field-aware
            # redaction even when a caller bypasses ``record_event``.
            payload=_jsonable(safe_payload),
            created_at=now,
        )
        session.add(event)
        run.last_event_at = now
        run.updated_at = now
        return event
