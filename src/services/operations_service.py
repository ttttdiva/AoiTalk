"""Trusted Operations Kernel v1 service layer.

The service is the only mutation boundary for EngagementOps records.  It
performs project ACL checks, computes hashes, appends timeline events and
guards every state transition with an optimistic ``version`` check.  No agent
endpoint is exposed here; callers identify the principal and the explicit
``actor_type`` is checked for human-only commands.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from inspect import isawaitable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, false, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from src.runtime_paths import HOME_ROOT
from .. import feature_modules
from ..memory.models import (
    ApplicationDraft,
    ArtifactVersion,
    ExternalAction,
    ExternalActionApproval,
    ExternalActionAttempt,
    ExternalActionReceipt,
    ExternalConnection,
    EngagementOpportunity,
    OperationEvent,
    OpportunityEvaluation,
    Project,
    ProjectMember,
)
from ..memory.models.operations import (
    _is_http_url_candidate,
    _is_sensitive_provenance_key,
    default_opportunity_title,
    safe_opportunity_title,
    sanitize_source_url,
)
from .operations_worklist import action_context, describe, list_work
from .operations_text import EVALUATION_COLLECTION_MAX_BYTES, OPERATIONS_TEXT_BYTE_LIMITS
from .project_context import has_project_read_access
from .project_permissions import (
    has_effective_project_permission,
)

class OperationsError(RuntimeError):
    """Base error raised by the operations service."""

    status_code = 400


class OperationsNotFoundError(OperationsError):
    status_code = 404


class OperationsAuthorizationError(OperationsError, PermissionError):
    status_code = 403


class OperationsConflictError(OperationsError):
    status_code = 409


class OperationsStaleVersionError(OperationsConflictError):
    """The optimistic version supplied by a caller is stale."""


class OperationsValidationError(OperationsError, ValueError):
    status_code = 422


class OperationsInvalidTransitionError(OperationsConflictError):
    """A state transition is not allowed by the kernel."""


class OperationsHumanRequiredError(OperationsAuthorizationError):
    """A command reserved for a human principal was invoked by an agent."""


_UNSET = object()
_ACTION_APPROVAL_HISTORY_LIMIT = 100
_ACTION_ATTEMPT_HISTORY_LIMIT = 100
_ACTION_TIMELINE_LIMIT = 200
MAX_ARTIFACT_PROVENANCE_BYTES = 64 * 1024


def _connection_snapshot(connection: ExternalConnection) -> dict[str, Any]:
    """Return the immutable, secret-free provider target identity."""

    return {
        "id": str(connection.id),
        "version": int(connection.version or 1),
        "provider_key": str(connection.provider_key),
        "remote_account_ref": connection.remote_account_ref,
    }


def _connection_target_matches(
    stored: Mapping[str, Any],
    connection: ExternalConnection,
) -> bool:
    """Compare execution-authority fields while allowing display-only edits."""

    current = _connection_snapshot(connection)
    return all(
        stored.get(key) == current.get(key)
        for key in ("id", "provider_key", "remote_account_ref")
    )


def _validated_external_url(value: Any, field: str) -> str | None:
    """Validate and normalize an untrusted external HTTP(S) URL."""

    rendered = _text(value, field, max_bytes=4_000)
    if rendered is None or not rendered.strip():
        return None
    normalized = sanitize_source_url(rendered)
    if normalized is None:
        raise OperationsValidationError(
            f"{field} must be an HTTP(S) URL without userinfo or sensitive query parameters"
        )
    return normalized


def _validated_source_url(value: Any) -> str | None:
    """Validate and normalize an untrusted opportunity source URL."""

    return _validated_external_url(value, "source_url")


def _bounded_page(limit: Any, offset: Any, *, maximum: int = 100) -> tuple[int, int]:
    """Normalize list pagination without allowing post-query filtering."""

    if isinstance(limit, bool) or isinstance(offset, bool):
        raise OperationsValidationError("limit and offset must be integers")
    try:
        limit_value = int(limit)
        offset_value = int(offset)
    except (TypeError, ValueError) as exc:
        raise OperationsValidationError("limit and offset must be integers") from exc
    if limit_value < 1 or limit_value > maximum:
        raise OperationsValidationError(f"limit must be between 1 and {maximum}")
    if offset_value < 0:
        raise OperationsValidationError("offset must be a non-negative integer")
    return limit_value, offset_value


def _json_safe(value: Any) -> Any:
    """Normalize JSON values into a deterministic, JSON-serializable shape."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise OperationsValidationError("non-finite numbers are not valid payload values")
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(subvalue) for key, subvalue in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, set):
        return sorted(_json_safe(item) for item in value)
    # Pydantic models and similar DTOs commonly expose model_dump().
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _json_safe(model_dump(mode="json"))
    raise OperationsValidationError(f"value of type {type(value).__name__} is not JSON serializable")


def _validated_provenance(value: Any) -> Any:
    """Validate and canonicalize URL-like values before JSON normalization.

    Provenance is metadata, so ordinary prose and non-HTTP strings are kept
    byte-for-byte.  A complete absolute HTTP(S) scalar is treated as a URL and
    must pass the same public sanitizer used for source/receipt URLs.
    """

    if isinstance(value, Mapping):
        return {
            key: _validated_provenance(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_validated_provenance(item) for item in value]
    if _is_http_url_candidate(value):
        normalized = sanitize_source_url(value)
        if normalized is None:
            raise OperationsValidationError("artifact provenance contains unsafe URL")
        return normalized
    return value


def canonical_json(value: Any) -> str:
    """Return deterministic compact JSON for hashing and idempotency."""

    try:
        normalized = _json_safe(value)
        rendered = json.dumps(
            normalized,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        # ``ensure_ascii=False`` intentionally preserves Unicode, but an
        # unpaired surrogate would otherwise fail later at a less controlled
        # hashing/DB boundary.  Validate the exact bytes produced by callers
        # and map all serializer failures to the public validation error.
        rendered.encode("utf-8")
        return rendered
    except OperationsValidationError:
        raise
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError, MemoryError):
        raise OperationsValidationError("value cannot be canonicalized") from None


def canonicalize_payload(value: Any) -> str:
    """Compatibility alias used by API/tests."""

    return canonical_json(value)


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_text(value: str) -> str:
    return sha256_bytes(value.encode("utf-8"))


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))


def payload_hash(value: Any) -> str:
    return sha256_json(value)


def _parse_datetime(value: datetime | str | None) -> datetime | None:
    if value is None:
        return value
    if isinstance(value, datetime):
        parsed = value
    else:
        if not isinstance(value, str) or not value.strip():
            raise OperationsValidationError("provider_observed_at must be an ISO datetime")
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise OperationsValidationError("provider_observed_at must be an ISO datetime") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


_CREDENTIAL_REF_RE = re.compile(
    r"^(?:vault|secret|credential)://[A-Za-z0-9][A-Za-z0-9._/-]{0,479}$"
)
_PROTECTED_INPUT_MARKERS = (
    "api_key",
    "authorization",
    "browser_context",
    "browser_data",
    "browser_profile",
    "browser_state",
    "cookie",
    "credential",
    "passphrase",
    "password",
    "secret",
    "token",
)


def _credential_reference(value: Any) -> str | None:
    rendered = _text(value, "credential_ref", max_bytes=512)
    if rendered is None:
        return None
    if _CREDENTIAL_REF_RE.fullmatch(rendered) is None:
        raise OperationsValidationError(
            "credential_ref must be an opaque vault/secret/credential reference"
        )
    return rendered


def _is_media_vault_reference(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("credential://media-platform/")


def _reject_protected_input_keys(value: Any, *, field: str) -> None:
    """Reject secret-shaped keys before arbitrary JSON reaches persistence."""

    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).strip().casefold().replace("-", "_")
            if _is_sensitive_provenance_key(key) or normalized in _PROTECTED_INPUT_MARKERS:
                raise OperationsValidationError(
                    f"{field} must not contain protected key {normalized!r}"
                )
            _reject_protected_input_keys(item, field=field)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_protected_input_keys(item, field=field)


def _normalize_confirmation_level(value: str | None) -> str:
    normalized = str(value or "human_confirmed").strip().lower()
    aliases = {
        "human": "human_confirmed",
        "manual": "human_confirmed",
        "provider": "provider_confirmed",
        "confirmed": "provider_confirmed",
        "reconcile": "reconciled",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in {"human_confirmed", "provider_confirmed", "reconciled"}:
        raise OperationsValidationError("confirmation_level is invalid")
    return normalized


# ``complete_attempt`` is intentionally a human-facing service method.  A
# provider adapter is the only code path that may mark a provider attempt as
# succeeded directly; the opaque sentinel keeps that authority out of the
# HTTP/Pydantic surface (and cannot be forged by a JSON caller).
_PROVIDER_ADAPTER_CONFIRMATION_TOKEN = object()


def _has_provider_success_evidence(
    *,
    provider_receipt_ref: str | None,
    remote_resource_id: str | None,
    remote_status: str | None,
    provider_observed_at: datetime | None,
    evidence_artifact_ids: Sequence[Any] | None,
    evidence_note: str | None,
) -> bool:
    """Return whether a provider success has a bounded receipt/postcondition.

    A free-form result summary is deliberately not evidence: it is caller
    narration and can be fabricated without a provider observation.  A
    provider receipt reference is sufficient on its own.  Otherwise the
    remote resource identity must be paired with at least one bounded
    postcondition/evidence field that has already passed service validation.
    """

    if provider_receipt_ref is not None and str(provider_receipt_ref).strip():
        return True
    if remote_resource_id is None or not str(remote_resource_id).strip():
        return False
    return bool(
        (remote_status is not None and str(remote_status).strip())
        or provider_observed_at is not None
        or (evidence_note is not None and str(evidence_note).strip())
        or bool(evidence_artifact_ids)
    )


def _artifact_storage_root() -> Path:
    configured = os.environ.get("AOITALK_OPERATIONS_ARTIFACT_ROOT", "").strip()
    if configured:
        root = Path(configured).expanduser()
    else:
        # Keep the default under the repository's existing runtime data area;
        # callers only receive the opaque relative storage_ref.
        root = HOME_ROOT / "data" / "operations_artifacts"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _persist_artifact_bytes(data: bytes, digest: str) -> str:
    """Persist bytes in a content-addressed file, atomically and idempotently."""

    root = _artifact_storage_root()
    target = root / digest
    if target.exists():
        try:
            existing = target.read_bytes()
        except OSError as exc:
            raise OperationsError("artifact storage is unavailable") from exc
        if sha256_bytes(existing) != digest or len(existing) != len(data):
            raise OperationsConflictError("content-addressed artifact storage mismatch")
    else:
        temporary = root / f".{digest}.{uuid4().hex}.tmp"
        try:
            with temporary.open("xb") as handle:
                handle.write(data)
            try:
                os.replace(temporary, target)
            except FileExistsError:
                # Another request won the race; verify its content below.
                pass
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        if not target.exists():
            raise OperationsError("artifact storage write failed")
    return f"operations_artifacts/{digest}"


def _as_uuid(value: UUID | str | None, label: str, *, required: bool = True) -> UUID | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise OperationsValidationError(f"{label} is required")
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise OperationsValidationError(f"{label} is not a valid UUID") from exc


def _actor_field(actor: Any, name: str, default: Any = None) -> Any:
    if isinstance(actor, Mapping):
        return actor.get(name, default)
    return getattr(actor, name, default)


def _actor_id(actor: Any) -> UUID:
    raw = _actor_field(actor, "id") or _actor_field(actor, "user_id")
    value = _as_uuid(raw, "actor id")
    assert value is not None
    return value


def _actor_type(actor: Any) -> str:
    if _actor_field(actor, "is_agent", False):
        return "agent"
    raw = _actor_field(actor, "actor_type", None)
    if raw is None:
        return "unknown"
    value = str(raw).strip().lower()
    return value if value in {"human", "agent", "system"} else "unknown"


async def _validate_typed_origin(
    session: Any,
    *,
    origin_agent_id: UUID | str | None = None,
    origin_agent_run_id: UUID | str | None = None,
    origin_work_item_id: UUID | str | None = None,
) -> tuple[UUID | None, UUID | None, UUID | None]:
    """Validate trusted Agent-origin links without changing human ownership."""

    if origin_agent_id is None and origin_agent_run_id is None:
        if origin_work_item_id is None:
            return None, None, None
    agent_uuid = _as_uuid(origin_agent_id, "origin_agent_id", required=False)
    run_uuid = _as_uuid(origin_agent_run_id, "origin_agent_run_id", required=False)
    work_item_uuid = _as_uuid(origin_work_item_id, "origin_work_item_id", required=False)
    if origin_agent_id is not None and agent_uuid is None:
        raise OperationsValidationError("origin_agent_id is invalid")
    if origin_agent_run_id is not None and run_uuid is None:
        raise OperationsValidationError("origin_agent_run_id is invalid")
    if origin_work_item_id is not None and work_item_uuid is None:
        raise OperationsValidationError("origin_work_item_id is invalid")
    from ..memory.models import Agent, AgentRun
    from ..memory.models import AgentWorkItem

    if agent_uuid is None and run_uuid is not None:
        run = await session.get(AgentRun, run_uuid)
        agent_uuid = getattr(run, "agent_id", None) if run is not None else None
    if agent_uuid is None and work_item_uuid is not None:
        work_item = await session.get(AgentWorkItem, work_item_uuid)
        agent_uuid = getattr(work_item, "assigned_agent_id", None) if work_item is not None else None
    agent = await session.get(Agent, agent_uuid) if agent_uuid is not None else None
    if agent is None or str(getattr(agent, "state", "")) != "active":
        raise OperationsAuthorizationError("origin Agent is not active")
    if run_uuid is not None:
        run = await session.get(AgentRun, run_uuid)
        if run is None or run.agent_id != agent_uuid:
            raise OperationsConflictError("origin AgentRun is not bound to origin Agent")
    if work_item_uuid is not None:
        work_item = await session.get(AgentWorkItem, work_item_uuid)
        if work_item is None:
            raise OperationsNotFoundError("origin WorkItem was not found")
        # A typed origin must identify the exact assigned Agent. An
        # unassigned WorkItem is not a provenance grant for an arbitrary
        # active Agent.
        if agent_uuid is None or work_item.assigned_agent_id != agent_uuid:
            raise OperationsConflictError("origin WorkItem is not assigned to origin Agent")
        if run_uuid is not None:
            run_for_work = await session.get(AgentRun, run_uuid)
            if (
                run_for_work is None
                or getattr(run_for_work, "work_item_id", None) != work_item.id
                or getattr(run_for_work, "agent_revision_id", None)
                != getattr(work_item, "agent_revision_id", None)
            ):
                raise OperationsConflictError(
                    "origin AgentRun is not bound to origin WorkItem"
                )
        if run_uuid is not None and getattr(work_item, "active_agent_run_id", None) != run_uuid:
            raise OperationsConflictError("origin WorkItem is not bound to origin AgentRun")
    if run_uuid is not None:
        run = await session.get(AgentRun, run_uuid)
        if run is None or run.agent_id != agent_uuid:
            raise OperationsConflictError("origin AgentRun is not bound to origin Agent")
        if str(getattr(run, "status", "") or "") in {"succeeded", "failed", "cancelled"}:
            raise OperationsConflictError("origin AgentRun is no longer active")
    return agent_uuid, run_uuid, work_item_uuid


def _text(value: Any, label: str, *, required: bool = False, max_bytes: int = 1_000_000) -> str | None:
    if value is None:
        if required:
            raise OperationsValidationError(f"{label} is required")
        return None
    if not isinstance(value, str):
        raise OperationsValidationError(f"{label} must be a string")
    if required and not value.strip():
        raise OperationsValidationError(f"{label} must not be empty")
    if len(value.encode("utf-8")) > max_bytes:
        raise OperationsValidationError(f"{label} exceeds maximum size")
    return value


def _hash_list(values: Sequence[Any] | None) -> list[str]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise OperationsValidationError("artifact hashes must be a list")
    result: list[str] = []
    for raw in values:
        value = str(raw).strip().lower()
        if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
            raise OperationsValidationError("artifact hashes must be SHA-256 values")
        if value not in result:
            result.append(value)
    return result


def _id_list(values: Sequence[Any] | None) -> list[UUID]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise OperationsValidationError("artifact_version_ids must be a list")
    if len(values) > 100:
        raise OperationsValidationError("artifact_version_ids exceeds 100 items")
    result: list[UUID] = []
    for raw in values:
        value = _as_uuid(raw, "artifact_version_id")
        assert value is not None
        if value not in result:
            result.append(value)
    return result


_MEDIA_EXECUTION_MODES = frozenset({"manual", "provider"})


def _normalize_media_execution_mode(value: Any, *, default: str = "manual") -> str:
    rendered = str(value or default).strip().lower()
    if rendered not in _MEDIA_EXECUTION_MODES:
        raise OperationsValidationError("execution_mode must be manual or provider")
    return rendered


def _normalize_provider_adapter_value(
    value: Any,
    field: str,
    *,
    required: bool = False,
    max_bytes: int = 128,
) -> str | None:
    rendered = _text(value, field, required=required, max_bytes=max_bytes)
    if rendered is None:
        return None
    rendered = rendered.strip()
    if required and not rendered:
        raise OperationsValidationError(f"{field} is required")
    if not rendered:
        return None
    # Adapter identifiers are opaque server-owned keys, not URLs, paths or
    # arbitrary JSON.  Keep the grammar deliberately small so they are safe
    # to include in timeline/audit metadata.
    if (
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", rendered) is None
        or re.match(r"^[A-Za-z]:[/\\]", rendered)
        or "/../" in f"/{rendered}/"
        or rendered.endswith("/..")
    ):
        raise OperationsValidationError(f"{field} contains invalid characters")
    return rendered


class _KernelDefaults:
    """機能が登録されていないときの差し込み口。``feature_modules.operations_kernels()`` が上書きする。"""

    def _default_auth_status(self, provider: str) -> str:
        return "unknown"

    def _assert_connection_editable(self, connection: Any, metadata: Any) -> None:
        return None

    def _connection_delete_blockers(self) -> tuple:
        """``connection_id`` で接続を使っている記録と、その説明。"""
        return ()

    async def _delete_connection_schedules(self, session: Any, policies: list[Any]) -> None:
        return None

    def _project_opportunity(self, row: Any, payload: dict[str, Any], evaluation: Any = None) -> dict[str, Any]:
        return payload

    async def _assert_opportunity_archivable(self, session: Any, opportunity: Any, metadata: dict) -> None:
        return None

    def _engagement_providers(self) -> frozenset[str]:
        """案件を受注したときに作る Project の ``provider``。"""
        return frozenset()

    async def _assert_opportunity_ready(self, session: Any, opportunity: Any) -> None:
        return None

    async def _assert_application_approvable(
        self, session: Any, connection: Any, opportunity: Any, action: Any
    ) -> None:
        return None

    def _application_approved_reason(self) -> str:
        return "実応募を承認済み。"

    async def _application_block_code(
        self, session: Any, connection: Any, opportunity: Any, draft: Any
    ) -> str | None:
        return None

    def _is_media_action(self, action: Any) -> bool:
        return False

    async def _assert_media_action_integrity(self, session, actor, action, **_) -> None:
        return None

    async def _lock_media_publication_budget(self, session, actor, action):
        return None

    async def _claim_media_publication(self, session, action, budget) -> None:
        return None

    async def _record_publication_reservation(self, session, actor, action, attempt, budget) -> None:
        return None

    async def _media_not_submitted_evidence(self, session, actor, action, **_):
        return None

    async def _record_media_not_submitted(self, session, actor, action, attempt, evidence) -> None:
        return None

    async def _assert_no_unknown_media_provider_replay(self, session, action) -> None:
        return None

    def _listed_terms(self, row: Any) -> dict[str, Any]:
        """募集元のページから読める報酬・納期・締切。"""
        return {
            "reward_text": None, "reward_yen": None, "reward_kind": None, "reward_unit": None,
            "delivery_text": None, "deadline_at": None, "deadline_passed": False,
        }

    async def _worklist_scans(self, session: Any, ids: list[Any]) -> dict[Any, Any]:
        """案件ごとの最新の巡回判定。"""
        return {}

    def _worklist_conditions(self, now: datetime, fresh: Any) -> tuple[Any, Any]:
        """一覧の ``(直近の見送り, 新着として出す条件)``。"""
        return false(), fresh

    async def _action_content_titles(self, session: Any, actions: list[Any]) -> dict[Any, str]:
        """案件を持たない操作の対象名。"""
        return {}


class OperationsService(*feature_modules.operations_kernels(), _KernelDefaults):
    """Application service for trusted external operations."""

    def __init__(self, session: Any | None = None, provider_adapter: Any | None = None):
        # A bound session is convenient for focused tests; production routes
        # pass the session explicitly to each method.
        self.session = session
        # Provider adapters are intentionally dependency-injected and absent
        # from the production composition root until a provider-specific
        # private/draft contract is verified.  This keeps the default path
        # fail-closed while allowing deterministic contract tests to exercise
        # timeout/receipt/reconcile behavior without network calls.
        self.provider_adapter = provider_adapter

    def _resolve_session(self, session: Any | None) -> Any:
        resolved = session or self.session
        if resolved is None:
            raise OperationsValidationError("database session is required")
        return resolved

    async def _execute(self, session: Any, statement: Any) -> Any:
        result = session.execute(statement)
        if isawaitable(result):
            result = await result
        return result

    async def _scalar(self, session: Any, statement: Any) -> Any:
        result = await self._execute(session, statement)
        scalar = getattr(result, "scalar", None)
        if callable(scalar):
            return scalar()
        scalar_one_or_none = getattr(result, "scalar_one_or_none", None)
        if callable(scalar_one_or_none):
            return scalar_one_or_none()
        return result

    async def _scalars(self, session: Any, statement: Any) -> list[Any]:
        result = await self._execute(session, statement)
        scalars = getattr(result, "scalars", None)
        if callable(scalars):
            rows = scalars().all()
            return list(rows)
        return list(result or [])

    async def _flush_commit(self, session: Any) -> None:
        flush = getattr(session, "flush", None)
        if callable(flush):
            result = flush()
            if isawaitable(result):
                await result
        await self._commit(session)

    async def _flush_only(self, session: Any) -> None:
        flush = getattr(session, "flush", None)
        if callable(flush):
            result = flush()
            if isawaitable(result):
                await result

    async def _commit(self, session: Any) -> None:
        commit = getattr(session, "commit", None)
        if callable(commit):
            result = commit()
            if isawaitable(result):
                await result

    async def _rollback(self, session: Any) -> None:
        rollback = getattr(session, "rollback", None)
        if callable(rollback):
            result = rollback()
            if isawaitable(result):
                await result

    async def _get_project(self, session: Any, project_id: UUID | None) -> Project | None:
        if project_id is None:
            return None
        return await self._scalar(session, select(Project).where(Project.id == project_id).limit(1))

    async def _assert_access(
        self,
        session: Any,
        actor: Any,
        *,
        project_id: UUID | None,
        owner_user_id: UUID | None = None,
        permission: str = "read",
    ) -> UUID:
        actor_id = _actor_id(actor)
        role = str(_actor_field(actor, "role", "") or "").lower()
        if project_id is None:
            if owner_user_id is not None and actor_id == owner_user_id:
                return actor_id
            if role == "admin":
                return actor_id
            raise OperationsAuthorizationError("operation access denied")
        project = await self._get_project(session, project_id)
        if project is None or getattr(project, "deleted_at", None) is not None:
            raise OperationsNotFoundError("project not found")
        if role == "admin":
            return actor_id
        # Keep read behavior aligned with the canonical project context helper.
        if permission == "read":
            allowed = await has_project_read_access(
                session,
                project,
                user_id=str(actor_id),
                user_role=role or None,
            )
        else:
            member = await self._scalar(
                session,
                select(ProjectMember)
                .where(ProjectMember.project_id == project_id, ProjectMember.user_id == actor_id)
                .limit(1),
            )
            allowed = has_effective_project_permission(
                user_id=actor_id,
                user_role=role,
                project_owner_id=getattr(project, "owner_id", None),
                member_permissions=getattr(member, "permissions", None),
                permission=permission,
            )
        if not allowed:
            raise OperationsAuthorizationError("operation access denied")
        return actor_id

    async def _authorized_project_ids(self, session: Any, actor: Any) -> list[UUID]:
        """Resolve readable Projects through the canonical Project ACL helper.

        Scope-less collection reads must apply ACLs *before* LIMIT/OFFSET.  A
        caller-owned row in another user's Project is not a personal grant;
        only the canonical ``has_project_read_access`` decision can authorize
        that Project.  The resulting IDs are then used in one SQL predicate so
        pagination cannot leak gaps or shift across unauthorized rows.
        """

        actor_id = _actor_id(actor)
        role = str(_actor_field(actor, "role", "") or "").strip().lower() or None
        if role == "admin":
            return await self._scalars(
                session,
                select(Project.id)
                .where(Project.deleted_at.is_(None))
                .order_by(Project.created_at.asc(), Project.id.asc()),
            )
        result = await self._execute(
            session,
            select(Project.id, Project.owner_id, ProjectMember.permissions)
            .outerjoin(
                ProjectMember,
                and_(
                    ProjectMember.project_id == Project.id,
                    ProjectMember.user_id == actor_id,
                ),
            )
            .where(
                Project.deleted_at.is_(None),
                or_(Project.owner_id == actor_id, ProjectMember.user_id == actor_id),
            )
            .order_by(Project.created_at.asc(), Project.id.asc()),
        )
        rows = result.all() if callable(getattr(result, "all", None)) else list(result or [])
        return [
            project_id
            for project_id, owner_id, permissions in rows
            if has_effective_project_permission(
                user_id=actor_id,
                user_role=role,
                project_owner_id=owner_id,
                member_permissions=permissions,
                permission="read",
            )
        ]

    async def _scope_less_condition(
        self,
        session: Any,
        actor: Any,
        model: Any,
    ) -> Any:
        """Build an ACL-filtered SQL condition for a scope-less collection."""

        actor_id = _actor_id(actor)
        project_ids = await self._authorized_project_ids(session, actor)
        personal = and_(model.project_id.is_(None), model.owner_user_id == actor_id)
        if not project_ids:
            return personal
        return or_(personal, model.project_id.in_(project_ids))

    async def _assert_human(self, actor: Any) -> UUID:
        actor_id = _actor_id(actor)
        actor_type = _actor_type(actor)
        # Admins are trusted human operators even when a repository adapter
        # omits the explicit ``actor_type`` marker.  An agent marker always
        # wins, so a mislabeled admin token cannot execute provider actions.
        role = str(_actor_field(actor, "role", "") or "").strip().lower()
        is_admin_human = role == "admin" and not bool(_actor_field(actor, "is_agent", False)) and actor_type == "unknown"
        if actor_type != "human" and not is_admin_human:
            raise OperationsHumanRequiredError("this command requires a human principal")
        return actor_id

    async def _assert_entity_access(
        self,
        session: Any,
        actor: Any,
        entity: Any,
        *,
        permission: str = "read",
    ) -> UUID:
        return await self._assert_access(
            session,
            actor,
            project_id=getattr(entity, "project_id", None),
            owner_user_id=getattr(entity, "owner_user_id", None),
            permission=permission,
        )

    async def _assert_create_scope(self, session: Any, actor: Any, project_id: UUID | None) -> UUID:
        """Authorize a new row before its owner_user_id exists."""

        actor_id = _actor_id(actor)
        if project_id is None:
            return actor_id
        await self._assert_access(session, actor, project_id=project_id, owner_user_id=None, permission="write")
        return actor_id

    async def _event(
        self,
        session: Any,
        *,
        actor: Any,
        entity_type: str,
        entity_id: UUID,
        event_type: str,
        owner_user_id: UUID,
        project_id: UUID | None,
        payload: Mapping[str, Any] | None = None,
    ) -> OperationEvent:
        event = OperationEvent(
            owner_user_id=owner_user_id,
            project_id=project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            event_type=event_type,
            actor_id=_actor_id(actor),
            actor_type=_actor_type(actor),
            payload_json=_json_safe(dict(payload or {})),
        )
        session.add(event)
        return event

    async def _get_or_404(
        self,
        session: Any,
        model: Any,
        entity_id: UUID | str,
        label: str,
        *,
        for_update: bool = False,
    ) -> Any:
        parsed = _as_uuid(entity_id, label)
        assert parsed is not None
        statement = select(model).where(model.id == parsed).limit(1)
        if for_update:
            statement = statement.with_for_update()
        value = await self._scalar(session, statement)
        if value is None:
            raise OperationsNotFoundError(f"{label} not found")
        return value

    async def _refresh_locked(self, session: Any, row: Any) -> None:
        """Refresh a locked row without discarding this session's pending edits."""
        if session.is_modified(row, include_collections=False):
            await session.flush([row])
        await session.refresh(row)

    async def _lock_opportunity(self, session: Any, opportunity_id: UUID | str) -> EngagementOpportunity:
        row = await self._get_or_404(session, EngagementOpportunity, opportunity_id, "opportunity_id", for_update=True)
        await self._refresh_locked(session, row)
        return row

    async def _lock_opportunity_before_action(self, session: Any, action_id: UUID | str) -> ExternalAction:
        """Use the archive lock order for opportunity-bound action mutations."""
        action = await self._get_or_404(session, ExternalAction, action_id, "action_id")
        opportunity_id = action.opportunity_id
        if opportunity_id is not None:
            opportunity = await self._lock_opportunity(session, opportunity_id)
            if opportunity.status == "archived":
                raise OperationsConflictError("アーカイブされた案件のアクションは変更できません")
        action = await self._scalar(session, select(ExternalAction).where(
            ExternalAction.id == _as_uuid(action_id, "action_id"),
        ).with_for_update())
        if action is None:
            raise OperationsNotFoundError("action_id not found")
        await self._refresh_locked(session, action)
        if action.opportunity_id != opportunity_id:
            raise OperationsConflictError("action opportunity changed")
        return action

    async def _check_expected_version(self, entity: Any, expected_version: int | None) -> None:
        if expected_version is None:
            raise OperationsValidationError("expected_version is required")
        try:
            expected = int(expected_version)
        except (TypeError, ValueError) as exc:
            raise OperationsValidationError("expected_version must be an integer") from exc
        actual = int(getattr(entity, "version", 0) or 0)
        if expected != actual:
            raise OperationsStaleVersionError(
                f"stale version: expected {expected}, current {actual}"
            )

    async def _artifact_rows(
        self,
        session: Any,
        actor: Any,
        artifact_ids: Sequence[Any],
        *,
        project_id: UUID | None,
    ) -> list[ArtifactVersion]:
        ids = _id_list(artifact_ids)
        if not ids:
            return []
        rows = await self._scalars(session, select(ArtifactVersion).where(ArtifactVersion.id.in_(ids)))
        by_id = {row.id: row for row in rows}
        if len(by_id) != len(ids):
            raise OperationsNotFoundError("artifact version not found")
        for row in rows:
            if row.project_id != project_id and row.project_id is not None:
                raise OperationsAuthorizationError("artifact belongs to another project")
            await self._assert_entity_access(session, actor, row, permission="read")
        return [by_id[item] for item in ids]

    # ------------------------------------------------------------------
    # External connections
    # ------------------------------------------------------------------

    async def create_connection(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        provider_key: str,
        display_name: str,
        remote_account_ref: str | None = None,
        auth_status: str | None = None,
        project_id: UUID | str | None = None,
        credential_ref: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        actor_id = _actor_id(actor)
        project_uuid = _as_uuid(project_id, "project_id", required=False)
        await self._assert_create_scope(session, actor, project_uuid)
        provider = _text(provider_key, "provider_key", required=True, max_bytes=120)
        name = _text(display_name, "display_name", required=True, max_bytes=255)
        status = _text(auth_status or self._default_auth_status(provider),
                       "auth_status", required=True, max_bytes=32)
        # credential_ref is opaque by contract.  It is intentionally never
        # copied into events or returned DTOs, and only strict reference URIs
        # are accepted even on trusted/internal service calls.
        opaque_ref = _credential_reference(credential_ref)
        if _is_media_vault_reference(opaque_ref):
            raise OperationsValidationError(
                "media credential references are owned by the credential vault"
            )
        _reject_protected_input_keys(metadata or {}, field="connection metadata")
        if "binding_mode" in (metadata or {}):
            raise OperationsValidationError("managed connection mode cannot be supplied")
        connection = ExternalConnection(
            owner_user_id=actor_id,
            project_id=project_uuid,
            provider_key=provider,
            display_name=name,
            remote_account_ref=_text(remote_account_ref, "remote_account_ref", max_bytes=255),
            credential_ref=opaque_ref,
            auth_status=status,
            metadata_json=_json_safe(dict(metadata or {})),
        )
        session.add(connection)
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="connection",
            entity_id=connection.id,
            event_type="connection.created",
            owner_user_id=actor_id,
            project_id=project_uuid,
            payload={"provider_key": provider, "auth_status": status},
        )
        await self._flush_commit(session)
        return connection.to_safe_dict()

    async def list_connections(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        project_id: UUID | str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        project_uuid = _as_uuid(project_id, "project_id", required=False)
        page_limit, page_offset = _bounded_page(limit, offset)
        if project_uuid is not None:
            await self._assert_access(session, actor, project_id=project_uuid, permission="read")
            scope_condition = ExternalConnection.project_id == project_uuid
        else:
            scope_condition = await self._scope_less_condition(
                session,
                actor,
                ExternalConnection,
            )
        rows = await self._scalars(
            session,
            select(ExternalConnection)
            .where(scope_condition)
            .order_by(ExternalConnection.created_at.desc(), ExternalConnection.id.desc())
            .limit(page_limit)
            .offset(page_offset),
        )
        return [row.to_safe_dict() for row in rows]

    async def get_connection(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        connection_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or connection_id is None:
            raise OperationsValidationError("actor and connection_id are required")
        connection = await self._get_or_404(session, ExternalConnection, connection_id, "connection_id")
        await self._assert_entity_access(session, actor, connection, permission="read")
        return connection.to_safe_dict()

    async def update_connection(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        connection_id: UUID | str | None = None,
        *,
        expected_version: int | None,
        provider_key: str | None = None,
        display_name: str | None = None,
        remote_account_ref: str | None | object = _UNSET,
        auth_status: str | None = None,
        credential_ref: str | None | object = _UNSET,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or connection_id is None:
            raise OperationsValidationError("actor and connection_id are required")
        connection = await self._get_or_404(session, ExternalConnection, connection_id, "connection_id", for_update=True)
        await self._assert_entity_access(session, actor, connection, permission="write")
        self._assert_connection_editable(connection, metadata)
        if _is_media_vault_reference(connection.credential_ref):
            raise OperationsAuthorizationError(
                "vault-owned credential connections must be changed through the credential vault"
            )
        await self._check_expected_version(connection, expected_version)
        if provider_key is not None:
            connection.provider_key = _text(provider_key, "provider_key", required=True, max_bytes=120)
        if display_name is not None:
            connection.display_name = _text(display_name, "display_name", required=True, max_bytes=255)
        if remote_account_ref is not _UNSET:
            connection.remote_account_ref = _text(remote_account_ref, "remote_account_ref", max_bytes=255)
        if auth_status is not None:
            connection.auth_status = _text(auth_status, "auth_status", required=True, max_bytes=32)
        if credential_ref is not _UNSET:
            next_credential_ref = _credential_reference(credential_ref)
            if _is_media_vault_reference(next_credential_ref):
                raise OperationsAuthorizationError(
                    "media credential references are owned by the credential vault"
                )
            connection.credential_ref = next_credential_ref
        if metadata is not None:
            _reject_protected_input_keys(metadata, field="connection metadata")
            connection.metadata_json = _json_safe(dict(metadata))
        connection.version = int(connection.version or 1) + 1
        await self._flush_only(session)
        actor_id = _actor_id(actor)
        await self._event(
            session,
            actor=actor,
            entity_type="connection",
            entity_id=connection.id,
            event_type="connection.updated",
            owner_user_id=connection.owner_user_id,
            project_id=connection.project_id,
            payload={"version": connection.version},
        )
        await self._flush_commit(session)
        return connection.to_safe_dict()

    async def delete_connection(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        connection_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        """接続を消す。案件・応募・外部アカウントなどの記録が使っている間は消さない。"""
        from ..memory.models.agent_automation import AgentActionPolicy, AgentActionPolicyRevision
        # edition:personal begin voice
        from ..memory.models.telephony import TelephonyRoute
        # edition:personal end voice

        session = self._resolve_session(session)
        if actor is None or connection_id is None:
            raise OperationsValidationError("actor and connection_id are required")
        connection = await self._get_or_404(session, ExternalConnection, connection_id, "connection_id", for_update=True)
        await self._assert_entity_access(session, actor, connection, permission="write")
        blockers = [
            (EngagementOpportunity, "この接続の案件が残っているため削除できません。"),
            (ExternalAction, "この接続の応募や投稿の記録が残っているため削除できません。"),
            *self._connection_delete_blockers(),
        ]
        # edition:personal begin voice
        blockers.append((TelephonyRoute, "この接続を使う電話の設定が残っているため削除できません。"))
        # edition:personal end voice
        for model, sentence in blockers:
            if await self._scalar(session, select(model.id).where(model.connection_id == connection.id).limit(1)):
                raise OperationsConflictError(sentence)
        policies = await self._scalars(session, select(AgentActionPolicy).where(AgentActionPolicy.id.in_(
            select(AgentActionPolicyRevision.policy_id).where(AgentActionPolicyRevision.connection_id == connection.id))))
        if any(policy.state == "active" for policy in policies):
            raise OperationsConflictError("「巡回と応募」をオフにしてから削除してください。")
        await self._delete_connection_schedules(session, policies)
        for policy in policies:
            await session.execute(delete(AgentActionPolicyRevision).where(
                AgentActionPolicyRevision.policy_id == policy.id))
            await session.delete(policy)
        await self._flush_only(session)
        result = {"id": str(connection.id), "deleted": True}
        await self._event(
            session,
            actor=actor,
            entity_type="connection",
            entity_id=connection.id,
            event_type="connection.deleted",
            owner_user_id=connection.owner_user_id,
            project_id=connection.project_id,
            payload={"provider_key": connection.provider_key},
        )
        await session.delete(connection)
        await self._flush_commit(session)
        return result

    # ------------------------------------------------------------------
    # Artifacts and opportunities
    # ------------------------------------------------------------------

    async def create_artifact(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        content: bytes | bytearray | None = None,
        filename: str | None = None,
        mime_type: str = "application/octet-stream",
        project_id: UUID | str | None = None,
        provenance: Mapping[str, Any] | None = None,
        sha256: str | None = None,
        size_bytes: int | None = None,
        storage_ref: str | None = None,
        _defer_commit: bool = False,
        _snapshot: Any | None = None,
    ) -> dict[str, Any]:
        """Register bytes; product binding may own the final database commit."""
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        actor_id = _actor_id(actor)
        project_uuid = _as_uuid(project_id, "project_id", required=False)
        await self._assert_create_scope(session, actor, project_uuid)
        data: bytes | None = None
        if content is not None:
            if isinstance(content, bytearray):
                data = bytes(content)
            elif isinstance(content, bytes):
                data = content
            else:
                raise OperationsValidationError("content must be bytes")
        if data is None and _snapshot is None:
            raise OperationsValidationError(
                "artifact content is required; unverified references cannot be registered"
            )
        if data is not None and len(data) > 25 * 1024 * 1024:
            raise OperationsValidationError("artifact content exceeds 25 MiB")
        if _snapshot is not None:
            from .artifact_snapshot_storage import ArtifactSnapshot, MAX_SNAPSHOT_BYTES
            if (data is not None or not isinstance(_snapshot, ArtifactSnapshot)
                    or not 0 < _snapshot.size_bytes <= MAX_SNAPSHOT_BYTES):
                raise OperationsValidationError("invalid internal artifact snapshot")
            computed_hash, computed_size = _snapshot.sha256, _snapshot.size_bytes
        else:
            computed_hash = sha256_bytes(data)
            computed_size = len(data)
        if sha256 is not None and str(sha256).strip().lower() != computed_hash:
            raise OperationsValidationError("sha256 does not match content")
        if size_bytes is not None and int(size_bytes) != computed_size:
            raise OperationsValidationError("size_bytes does not match content")
        sha_value, size_value = computed_hash, computed_size
        if storage_ref is not None:
            raise OperationsValidationError("client supplied storage_ref is not supported")
        if provenance is None:
            provenance_input: Mapping[str, Any] = {}
        elif isinstance(provenance, Mapping):
            provenance_input = dict(provenance)
        else:
            raise OperationsValidationError("provenance must be an object")
        _reject_protected_input_keys(provenance_input, field="artifact provenance")
        if "artifact_stream_v1" in provenance_input:
            raise OperationsValidationError("artifact stream integrity is server managed")
        if _snapshot is not None:
            provenance_input["artifact_stream_v1"] = _snapshot.integrity
        # URL-like provenance is validated before JSON conversion, size
        # accounting, filesystem writes, or database mutation.
        try:
            provenance_value = _json_safe(_validated_provenance(provenance_input))
            provenance_bytes = len(canonical_json(provenance_value).encode("utf-8"))
        except OperationsValidationError:
            raise
        except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError, MemoryError):
            raise OperationsValidationError("artifact provenance is invalid") from None
        if provenance_bytes > MAX_ARTIFACT_PROVENANCE_BYTES:
            raise OperationsValidationError("artifact provenance exceeds 64 KiB")
        mime = _text(mime_type, "mime_type", required=True, max_bytes=255)
        name = _text(filename, "filename", max_bytes=512)
        # Content-addressed registration is idempotent for the same owner,
        # scope, hash, size and MIME.  It never mutates the existing version.
        identity_conditions = [
            ArtifactVersion.sha256 == sha_value,
            ArtifactVersion.size_bytes == size_value,
            ArtifactVersion.mime_type == mime,
        ]
        if project_uuid is None:
            identity_conditions.extend(
                [
                    ArtifactVersion.owner_user_id == actor_id,
                    ArtifactVersion.project_id.is_(None),
                ]
            )
        else:
            identity_conditions.extend(
                [
                    ArtifactVersion.owner_user_id == actor_id,
                    ArtifactVersion.project_id == project_uuid,
                ]
            )
        existing = await self._scalar(
            session,
            select(ArtifactVersion).where(*identity_conditions).limit(1),
        )
        if existing is not None:
            return existing.to_safe_dict()
        generated_storage_ref = f"operations_artifacts/{sha_value}" if _snapshot is not None else _persist_artifact_bytes(data, sha_value)
        artifact = ArtifactVersion(
            owner_user_id=actor_id,
            project_id=project_uuid,
            filename=name,
            sha256=sha_value,
            size_bytes=size_value,
            mime_type=mime,
            storage_ref=generated_storage_ref,
            provenance_json=provenance_value,
            created_by=actor_id,
        )
        session.add(artifact)
        try:
            await self._flush_only(session)
        except IntegrityError:
            # The fast SELECT above is intentionally retained for the common
            # path, while the unique partial index closes the concurrent race.
            # Roll back only the losing transaction, then resolve the exact
            # identity in the same session.  The content-addressed file is
            # shared and must never be deleted by the losing request.
            await self._rollback(session)
            existing = await self._scalar(
                session,
                select(ArtifactVersion).where(*identity_conditions).limit(1),
            )
            if existing is None:
                raise
            return existing.to_safe_dict()
        await self._event(
            session,
            actor=actor,
            entity_type="artifact",
            entity_id=artifact.id,
            event_type="artifact.created",
            owner_user_id=actor_id,
            project_id=project_uuid,
            payload={"sha256": sha_value, "size_bytes": size_value, "mime_type": mime},
        )
        if _defer_commit:
            # Internal composition only: the product binder atomically commits
            # ArtifactVersion, artifact.created, and its explicit source binding.
            await self._flush_only(session)
        else:
            await self._flush_commit(session)
        return artifact.to_safe_dict()


    async def get_artifact_content(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        artifact_id: UUID | str | None = None,
    ) -> tuple[dict[str, Any], bytes]:
        """Return an authorized artifact projection and its verified bytes."""

        session = self._resolve_session(session)
        if actor is None or artifact_id is None:
            raise OperationsValidationError("actor and artifact_id are required")
        artifact = await self._get_or_404(session, ArtifactVersion, artifact_id, "artifact_id")
        await self._assert_entity_access(session, actor, artifact, permission="read")
        storage_ref = str(artifact.storage_ref or "")
        prefix = "operations_artifacts/"
        digest = storage_ref[len(prefix):] if storage_ref.startswith(prefix) else ""
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or digest != artifact.sha256:
            raise OperationsNotFoundError("artifact content is not available")
        expected_size = int(artifact.size_bytes or 0)
        if expected_size < 0 or expected_size > 25 * 1024 * 1024:
            raise OperationsConflictError("artifact content exceeds its size limit")
        try:
            # Bound the read even if the stored file was replaced with larger
            # bytes. One extra byte detects growth without loading the file.
            with (_artifact_storage_root() / digest).open("rb") as stream:
                data = stream.read(expected_size + 1)
        except OSError:
            raise OperationsNotFoundError("artifact content is not available") from None
        if sha256_bytes(data) != artifact.sha256 or len(data) != int(artifact.size_bytes or 0):
            raise OperationsConflictError("artifact content does not match its hash")
        return artifact.to_safe_dict(), data

    # Common names used by integrations/tests.
    upload_artifact = create_artifact
    register_artifact = create_artifact

    async def create_opportunity(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        title: str | None = None,
        source_url: str | None = None,
        source_text: str | None = None,
        source_snapshot: Mapping[str, Any] | Sequence[Any] | str | None = None,
        source_snapshot_hash: str | None = None,
        connection_id: UUID | str | None = None,
        project_id: UUID | str | None = None,
        status: str = "open",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        actor_id = _actor_id(actor)
        project_uuid = _as_uuid(project_id, "project_id", required=False)
        await self._assert_create_scope(session, actor, project_uuid)
        title_value = _text(title, "title", max_bytes=500)
        if not title_value or not title_value.strip():
            title_value = default_opportunity_title(source_url)
        connection_uuid = _as_uuid(connection_id, "connection_id", required=False)
        if connection_uuid is not None:
            connection = await self._get_or_404(session, ExternalConnection, connection_uuid, "connection_id")
            await self._assert_entity_access(session, actor, connection, permission="read")
            if connection.project_id != project_uuid:
                raise OperationsValidationError("connection and opportunity project_id must match")
        source_value = _text(source_text, "source_text", max_bytes=1_000_000)
        snapshot_value: Any = {"sha256": None}
        if source_snapshot is not None:
            snapshot_value = _json_safe(source_snapshot)
            computed_snapshot_hash = sha256_json(snapshot_value)
        elif source_value is not None:
            computed_snapshot_hash = sha256_text(source_value)
            snapshot_value = {"sha256": computed_snapshot_hash}
        else:
            computed_snapshot_hash = None
            snapshot_value = {}
        snapshot_hash = str(source_snapshot_hash or computed_snapshot_hash or "").strip().lower() or None
        if source_snapshot_hash is not None:
            if len(snapshot_hash or "") != 64 or any(ch not in "0123456789abcdef" for ch in snapshot_hash or ""):
                raise OperationsValidationError("source_snapshot_hash must be a SHA-256 value")
            if computed_snapshot_hash is not None and snapshot_hash != computed_snapshot_hash:
                raise OperationsValidationError("source_snapshot_hash does not match source snapshot")
        _reject_protected_input_keys(metadata or {}, field="opportunity metadata")
        source_url_value = _validated_source_url(source_url)
        opportunity = EngagementOpportunity(
            owner_user_id=actor_id,
            project_id=project_uuid,
            connection_id=connection_uuid,
            title=title_value,
            source_url=source_url_value,
            source_text=source_value,
            source_snapshot_hash=snapshot_hash,
            source_snapshot_json=snapshot_value,
            status=_text(status, "status", required=True, max_bytes=32),
            metadata_json=_json_safe(dict(metadata or {})),
            created_by=actor_id,
        )
        session.add(opportunity)
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="opportunity",
            entity_id=opportunity.id,
            event_type="opportunity.created",
            owner_user_id=actor_id,
            project_id=project_uuid,
            payload={"title": title_value, "source_snapshot_hash": snapshot_hash},
        )
        await self._flush_commit(session)
        return opportunity.to_safe_dict()

    async def list_opportunities(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        project_id: UUID | str | None = None,
        connection_id: UUID | str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        project_uuid = _as_uuid(project_id, "project_id", required=False)
        page_limit, page_offset = _bounded_page(limit, offset)
        if project_uuid is not None:
            await self._assert_access(session, actor, project_id=project_uuid, permission="read")
            scope_condition = EngagementOpportunity.project_id == project_uuid
        else:
            scope_condition = await self._scope_less_condition(
                session,
                actor,
                EngagementOpportunity,
            )
        conditions: list[Any] = [scope_condition]
        if status != "archived":
            conditions.append(EngagementOpportunity.status != "archived")
        if connection_id is not None:
            conditions.append(EngagementOpportunity.connection_id == _as_uuid(connection_id, "connection_id"))
        if status is not None:
            conditions.append(EngagementOpportunity.status == str(status))
        rows = await self._scalars(
            session,
            select(EngagementOpportunity)
            .where(*conditions)
            .order_by(EngagementOpportunity.created_at.desc(), EngagementOpportunity.id.desc())
            .limit(page_limit)
            .offset(page_offset),
        )
        latest_evaluations: dict[UUID, OpportunityEvaluation] = {}
        if rows:
            evaluation_rows = await self._scalars(
                session,
                select(OpportunityEvaluation)
                .where(OpportunityEvaluation.opportunity_id.in_([row.id for row in rows]))
                .order_by(OpportunityEvaluation.version.desc()),
            )
            for evaluation in evaluation_rows:
                latest_evaluations.setdefault(evaluation.opportunity_id, evaluation)
        return [
            self._project_opportunity(row, row.to_safe_dict(), latest_evaluations.get(row.id))
            for row in rows
        ]

    async def list_work(
        self, session: Any | None = None, actor: Any | None = None, *,
        view: str = "current", query: str | None = None, limit: int = 100, offset: int = 0,
    ) -> dict[str, Any]:
        """案件タブの一覧。段階、報酬、締切を1回の読み取りで返す。"""
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        page_limit, page_offset = _bounded_page(limit, offset)
        return await list_work(self, session, actor, view=view, query=query, limit=page_limit, offset=page_offset)

    async def expire_pending_applications(self, session: Any) -> int:
        """Close unsent proposals without recording a decision on behalf of the owner."""
        pending = select(ExternalAction.id).where(
            ExternalAction.opportunity_id == EngagementOpportunity.id,
            ExternalAction.action_type == "engagement.submit_application",
            ExternalAction.status == "proposed",
        ).exists()
        candidates = select(EngagementOpportunity).where(EngagementOpportunity.status == "open", pending)
        expired = [work.id for work in await self._scalars(session, candidates)
                   if self._listed_terms(work)["deadline_passed"]]
        count = 0
        for ident in sorted(expired):
            # Same lock order as approval. Discovery can race a deadline extension or a decision.
            work = await self._lock_opportunity(session, ident)
            if work.status != "open" or not self._listed_terms(work)["deadline_passed"]:
                continue
            actions = await self._scalars(session, select(ExternalAction).where(
                ExternalAction.opportunity_id == ident,
            ).order_by(ExternalAction.created_at, ExternalAction.id).with_for_update()
                .execution_options(populate_existing=True))
            proposals = [a for a in actions if a.action_type == "engagement.submit_application"
                         and a.status == "proposed"]
            if not proposals:
                continue
            metadata = dict(work.metadata_json or {})
            for action in proposals:
                action.status = "cancelled"
                action.version += 1
                session.add(OperationEvent(
                    owner_user_id=action.owner_user_id, project_id=action.project_id, actor_type="system",
                    entity_type="action", entity_id=action.id, event_type="action.cancelled",
                    payload_json={"reason": "deadline_expired", "version": action.version,
                                  "action_version": action.action_version},
                ))
                count += 1
            # A separate submission or contract must remain available for reconciliation.
            if all(a.status in {"cancelled", "rejected"} for a in actions):
                metadata.update(external_action_id=str(proposals[-1].id), external_action_status="cancelled",
                                deadline_status="expired", screening_status="deadline_expired",
                                screening_reason="応募期限を過ぎたため自動終了")
                if not metadata.get("engagement_project_id"):
                    try:
                        await self._assert_opportunity_archivable(session, work, metadata)
                    except OperationsConflictError:
                        pass  # A fulfillment card is still active.
                    else:
                        metadata["archive"] = {"previous_status": work.status, "reason": "deadline_expired"}
                        work.status = "archived"
                work.metadata_json = metadata
        await session.commit()
        return count

    async def set_opportunity_archived(
        self, session: Any | None = None, actor: Any | None = None,
        opportunity_id: UUID | str | None = None, *, archived: bool,
    ) -> dict[str, Any]:
        """Change local visibility only; never send an external action."""
        from ..memory.models import Project

        session = self._resolve_session(session)
        if actor is None or opportunity_id is None:
            raise OperationsValidationError("actor and opportunity_id are required")
        await self._assert_human(actor)
        opportunity = await self._lock_opportunity(session, opportunity_id)
        await self._assert_entity_access(session, actor, opportunity, permission="write")
        metadata = dict(opportunity.metadata_json or {})
        if archived and opportunity.status != "archived":
            actions = await self._scalars(session, select(ExternalAction).where(
                ExternalAction.opportunity_id == opportunity.id,
            ).with_for_update())
            if any(action.status not in {"succeeded", "failed", "rejected", "cancelled"} for action in actions):
                raise OperationsConflictError("未完了の外部アクションを解決してからアーカイブしてください")
            await self._assert_opportunity_archivable(session, opportunity, metadata)
            archive = {"previous_status": opportunity.status}
            project_id = metadata.get("engagement_project_id")
            if project_id:
                project = await session.get(Project, _as_uuid(project_id, "engagement_project_id"), with_for_update=True)
                pm = dict(project.project_metadata or {}) if project else {}
                if project and pm.get("kind") == "client_engagement" and pm.get("provider") in self._engagement_providers() and pm.get("opportunity_id") == str(opportunity.id):
                    archive["project_id"] = str(project.id)
                    archive["project_was_completed"] = bool(project.is_completed)
                    project.is_completed = True
            metadata["archive"] = archive
            opportunity.status = "archived"
        elif not archived and opportunity.status == "archived":
            archive = metadata.get("archive")
            if not isinstance(archive, dict) or not archive.get("previous_status") or archive["previous_status"] == "archived":
                raise OperationsConflictError("復元前の案件状態がありません")
            if archive.get("project_id"):
                project = await session.get(Project, _as_uuid(archive["project_id"], "project_id"), with_for_update=True)
                pm = dict(project.project_metadata or {}) if project else {}
                if project and pm.get("kind") == "client_engagement" and pm.get("provider") in self._engagement_providers() and pm.get("opportunity_id") == str(opportunity.id):
                    project.is_completed = bool(archive.get("project_was_completed"))
            opportunity.status = archive["previous_status"]
            metadata.pop("archive", None)
        opportunity.metadata_json = metadata
        await self._flush_commit(session)
        return opportunity.to_safe_dict()

    async def get_opportunity(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        opportunity_id: UUID | str | None = None,
        *,
        include_versions: bool = True,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or opportunity_id is None:
            raise OperationsValidationError("actor and opportunity_id are required")
        opportunity = await self._get_or_404(session, EngagementOpportunity, opportunity_id, "opportunity_id")
        await self._assert_entity_access(session, actor, opportunity, permission="read")
        payload = opportunity.to_safe_dict()
        # The browser detail view is an authorized human/project read path;
        # unlike the safe list/projection above it may inspect the captured
        # source text.  Agent/tool projections must use to_safe_dict().
        payload["source_text"] = opportunity.source_text
        payload["source_snapshot"] = {
            "sha256": opportunity.source_snapshot_hash,
            "untrusted": True,
        }
        if include_versions:
            evaluations = await self._scalars(
                session,
                select(OpportunityEvaluation)
                .where(OpportunityEvaluation.opportunity_id == opportunity.id)
                .order_by(OpportunityEvaluation.version.desc())
                .limit(25),
            )
            drafts = await self._scalars(
                session,
                select(ApplicationDraft)
                .where(ApplicationDraft.opportunity_id == opportunity.id)
                .order_by(ApplicationDraft.version.desc())
                .limit(25),
            )
            actions = await self._scalars(
                session,
                select(ExternalAction)
                .where(ExternalAction.opportunity_id == opportunity.id)
                .order_by(ExternalAction.created_at.desc())
                .limit(25),
            )
            payload["evaluations"] = [item.to_safe_dict() for item in evaluations]
            payload["drafts"] = [item.to_safe_dict() for item in drafts]
            payload["actions"] = [item.to_safe_dict() for item in actions]
            payload["work"] = (await describe(self, session, [opportunity]))[0]
            latest_evaluation = evaluations[0] if evaluations else None
            self._project_opportunity(opportunity, payload, latest_evaluation)
        else:
            self._project_opportunity(opportunity, payload)
        return payload

    async def create_evaluation(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        opportunity_id: UUID | str | None = None,
        *,
        estimated_effort_hours: float | None = None,
        estimated_cost: float | None = None,
        estimated_revenue: float | None = None,
        fit: str | None = None,
        risks: Sequence[Any] | None = None,
        missing_requirements: Sequence[Any] | None = None,
        summary: str | None = None,
        evidence_refs: Sequence[Any] | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or opportunity_id is None:
            raise OperationsValidationError("actor and opportunity_id are required")
        opportunity = await self._get_or_404(session, EngagementOpportunity, opportunity_id, "opportunity_id", for_update=True)
        await self._assert_entity_access(session, actor, opportunity, permission="write")
        await self._assert_opportunity_ready(session, opportunity)
        for value, label in (
            (estimated_effort_hours, "estimated_effort_hours"),
            (estimated_cost, "estimated_cost"),
            (estimated_revenue, "estimated_revenue"),
        ):
            if value is not None and (not isinstance(value, (int, float)) or not math.isfinite(float(value))):
                raise OperationsValidationError(f"{label} must be a finite number")
        latest = await self._scalar(
            session,
            select(func.max(OpportunityEvaluation.version)).where(
                OpportunityEvaluation.opportunity_id == opportunity.id
            ),
        )
        version = int(latest or 0) + 1
        for value, field_name in (
            (risks or [], "evaluation risks"),
            (missing_requirements or [], "evaluation missing_requirements"),
            (evidence_refs or [], "evaluation evidence_refs"),
        ):
            _reject_protected_input_keys(value, field=field_name)
        for value, field_name in (
            (risks or [], "evaluation risks"),
            (missing_requirements or [], "evaluation missing_requirements"),
            (evidence_refs or [], "evaluation evidence_refs"),
        ):
            if len(canonical_json(value).encode("utf-8")) > EVALUATION_COLLECTION_MAX_BYTES:
                raise OperationsValidationError(f"{field_name} exceeds 16000 bytes")
        evaluation = OpportunityEvaluation(
            opportunity_id=opportunity.id,
            owner_user_id=opportunity.owner_user_id,
            project_id=opportunity.project_id,
            version=version,
            estimated_effort_hours=float(estimated_effort_hours) if estimated_effort_hours is not None else None,
            estimated_cost=float(estimated_cost) if estimated_cost is not None else None,
            estimated_revenue=float(estimated_revenue) if estimated_revenue is not None else None,
            fit=_text(fit, "fit", max_bytes=OPERATIONS_TEXT_BYTE_LIMITS["fit"]),
            risks=_json_safe(list(risks or [])),
            missing_requirements=_json_safe(list(missing_requirements or [])),
            summary=_text(summary, "summary", max_bytes=OPERATIONS_TEXT_BYTE_LIMITS["summary"]),
            evidence_refs=_json_safe(list(evidence_refs or [])),
            created_by=_actor_id(actor),
        )
        session.add(evaluation)
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="evaluation",
            entity_id=evaluation.id,
            event_type="evaluation.created",
            owner_user_id=evaluation.owner_user_id,
            project_id=evaluation.project_id,
            payload={"opportunity_id": str(opportunity.id), "version": version},
        )
        await self._flush_commit(session)
        return evaluation.to_safe_dict()

    # ``add_evaluation`` is kept as a concise service alias.
    add_evaluation = create_evaluation

    async def create_draft(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        opportunity_id: UUID | str | None = None,
        *,
        message: str,
        offered_price: float | None = None,
        currency: str | None = None,
        delivery_estimate: str | None = None,
        artifact_version_ids: Sequence[Any] | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or opportunity_id is None:
            raise OperationsValidationError("actor and opportunity_id are required")
        opportunity = await self._get_or_404(session, EngagementOpportunity, opportunity_id, "opportunity_id", for_update=True)
        await self._assert_entity_access(session, actor, opportunity, permission="write")
        await self._assert_opportunity_ready(session, opportunity)
        message_value = _text(message, "message", required=True, max_bytes=OPERATIONS_TEXT_BYTE_LIMITS["message"])
        if offered_price is not None and (
            not isinstance(offered_price, (int, float)) or not math.isfinite(float(offered_price))
        ):
            raise OperationsValidationError("offered_price must be a finite number")
        artifact_ids = _id_list(artifact_version_ids)
        artifacts = await self._artifact_rows(
            session,
            actor,
            artifact_ids,
            project_id=opportunity.project_id,
        )
        latest = await self._scalar(
            session,
            select(func.max(ApplicationDraft.version)).where(ApplicationDraft.opportunity_id == opportunity.id),
        )
        version = int(latest or 0) + 1
        canonical_payload = {
            "message": message_value,
            "offered_price": float(offered_price) if offered_price is not None else None,
            "currency": _text(currency, "currency", max_bytes=OPERATIONS_TEXT_BYTE_LIMITS["currency"]),
            "delivery_estimate": _text(delivery_estimate, "delivery_estimate", max_bytes=OPERATIONS_TEXT_BYTE_LIMITS["delivery_estimate"]),
            "artifact_version_ids": [str(item.id) for item in artifacts],
        }
        draft = ApplicationDraft(
            opportunity_id=opportunity.id,
            owner_user_id=opportunity.owner_user_id,
            project_id=opportunity.project_id,
            version=version,
            message=message_value,
            offered_price=canonical_payload["offered_price"],
            currency=canonical_payload["currency"],
            delivery_estimate=canonical_payload["delivery_estimate"],
            artifact_version_ids=canonical_payload["artifact_version_ids"],
            draft_hash=sha256_json(canonical_payload),
            created_by=_actor_id(actor),
        )
        session.add(draft)
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="draft",
            entity_id=draft.id,
            event_type="draft.created",
            owner_user_id=draft.owner_user_id,
            project_id=draft.project_id,
            payload={"opportunity_id": str(opportunity.id), "version": version, "draft_hash": draft.draft_hash},
        )
        await self._flush_commit(session)
        return draft.to_safe_dict()

    create_application_draft = create_draft

    # ------------------------------------------------------------------
    # External action proposal and exact human decisions
    # ------------------------------------------------------------------

    # Compatibility names used by API/repository adapters.
    async def _load_connection_and_draft(
        self,
        session: Any,
        actor: Any,
        *,
        connection_id: UUID | str,
        draft_id: UUID | str,
    ) -> tuple[ExternalConnection, ApplicationDraft, EngagementOpportunity]:
        connection = await self._get_or_404(session, ExternalConnection, connection_id, "connection_id")
        draft = await self._get_or_404(session, ApplicationDraft, draft_id, "application_draft_id")
        opportunity = await self._lock_opportunity(session, draft.opportunity_id)
        if opportunity.status == "archived":
            raise OperationsConflictError("アーカイブされた案件のアクションは変更できません")
        await self._assert_entity_access(session, actor, connection, permission="write")
        await self._assert_entity_access(session, actor, opportunity, permission="write")
        if connection.project_id != draft.project_id or opportunity.project_id != draft.project_id:
            raise OperationsValidationError("connection, opportunity and draft project_id must match")
        if connection.owner_user_id != draft.owner_user_id:
            # A project member can use a project connection, but personal
            # connections are never shareable across owners.
            if connection.project_id is None or draft.project_id is None:
                raise OperationsAuthorizationError("connection owner mismatch")
        return connection, draft, opportunity

    async def create_action(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        connection_id: UUID | str,
        application_draft_id: UUID | str,
        idempotency_key: str,
        payload: Mapping[str, Any] | None = None,
        origin_agent_id: UUID | str | None = None,
        origin_agent_run_id: UUID | str | None = None,
        origin_work_item_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        origin_agent_uuid, origin_run_uuid, origin_work_item_uuid = await _validate_typed_origin(
            session,
            origin_agent_id=origin_agent_id,
            origin_agent_run_id=origin_agent_run_id,
            origin_work_item_id=origin_work_item_id,
        )
        key = _text(idempotency_key, "idempotency_key", required=True, max_bytes=255)
        connection, draft, opportunity = await self._load_connection_and_draft(
            session,
            actor,
            connection_id=connection_id,
            draft_id=application_draft_id,
        )
        blocked = await self._application_block_code(session, connection, opportunity, draft)
        if blocked:
            raise OperationsConflictError(blocked)
        draft_payload = {
            "operation_key": "engagement.submit_application",
            "connection_id": str(connection.id),
            "connection": _connection_snapshot(connection),
            "opportunity_id": str(opportunity.id),
            "message": draft.message,
            "offered_price": draft.offered_price,
            "currency": draft.currency,
            "delivery_estimate": draft.delivery_estimate,
            "application_draft_id": str(draft.id),
            "draft_version": int(draft.version),
        }
        # v1 has one fixed operation contract.  Arbitrary provider payloads
        # would allow callers to persist secrets or override draft-bound
        # values, so only the canonical exact draft payload is accepted.
        if payload:
            raise OperationsValidationError("custom action payload fields are not supported")
        action_payload = dict(draft_payload)
        artifact_rows = await self._artifact_rows(
            session,
            actor,
            draft.artifact_version_ids or [],
            project_id=draft.project_id,
        )
        artifact_hashes = [str(item.sha256).lower() for item in artifact_rows]
        action_payload_hash = sha256_json(action_payload)
        scope_conditions = [ExternalAction.idempotency_key == key]
        if draft.project_id is None:
            scope_conditions.extend(
                [
                    ExternalAction.project_id.is_(None),
                    ExternalAction.owner_user_id == _actor_id(actor),
                ]
            )
        else:
            scope_conditions.append(ExternalAction.project_id == draft.project_id)
        existing = await self._scalar(
            session,
            select(ExternalAction)
            .where(*scope_conditions)
            .limit(1),
        )
        if existing is not None:
            if (
                existing.payload_hash != action_payload_hash
                or list(existing.artifact_hashes or []) != artifact_hashes
                or existing.origin_agent_id != origin_agent_uuid
                or existing.origin_agent_run_id != origin_run_uuid
                or existing.origin_work_item_id != origin_work_item_uuid
            ):
                raise OperationsConflictError("idempotency key is already bound to a different action hash")
            return await self.get_action(session, actor, existing.id)
        action = ExternalAction(
            owner_user_id=_actor_id(actor),
            project_id=draft.project_id,
            opportunity_id=opportunity.id,
            source_url=sanitize_source_url(opportunity.source_url),
            source_snapshot_hash=opportunity.source_snapshot_hash,
            connection_id=connection.id,
            application_draft_id=draft.id,
            application_draft_version=int(draft.version),
            action_type="engagement.submit_application",
            idempotency_key=key,
            payload_json=action_payload,
            payload_hash=action_payload_hash,
            artifact_hashes=artifact_hashes,
            action_version=1,
            version=1,
            status="proposed",
            created_by=_actor_id(actor),
            origin_agent_id=origin_agent_uuid,
            origin_agent_run_id=origin_run_uuid,
            origin_work_item_id=origin_work_item_uuid,
        )
        session.add(action)
        try:
            await self._flush_only(session)
        except IntegrityError:
            await self._rollback(session)
            existing = await self._scalar(
                session,
                select(ExternalAction)
                .where(*scope_conditions)
                .limit(1),
            )
            if existing is None:
                raise
            if (
                existing.payload_hash != action_payload_hash
                or list(existing.artifact_hashes or []) != artifact_hashes
                or existing.origin_agent_id != origin_agent_uuid
                or existing.origin_agent_run_id != origin_run_uuid
                or existing.origin_work_item_id != origin_work_item_uuid
            ):
                raise OperationsConflictError("idempotency key is already bound to a different action hash")
            return await self.get_action(session, actor, existing.id)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type="action.proposed",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={"action_version": 1, "version": 1, "payload_hash": action.payload_hash},
        )
        await self._flush_commit(session)
        return await self.get_action(session, actor, action.id)

    propose_action = create_action

    async def list_actions(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        project_id: UUID | str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        page_limit, page_offset = _bounded_page(limit, offset)
        project_uuid = _as_uuid(project_id, "project_id", required=False)
        if project_uuid is not None:
            await self._assert_access(session, actor, project_id=project_uuid, permission="read")
            scope_condition = ExternalAction.project_id == project_uuid
        else:
            scope_condition = await self._scope_less_condition(
                session,
                actor,
                ExternalAction,
            )
        conditions: list[Any] = [scope_condition]
        if status:
            conditions.append(ExternalAction.status == str(status))
        rows = await self._scalars(
            session,
            select(ExternalAction)
            .where(*conditions)
            .order_by(ExternalAction.created_at.desc(), ExternalAction.id.desc())
            .limit(page_limit)
            .offset(page_offset),
        )
        context = await action_context(self, session, list(rows))
        result: list[dict[str, Any]] = []
        for row in rows:
            item = {**row.to_safe_dict(), **context[row.id]}
            # Collection reads are bounded metadata projections.  Exact
            # payload/source inspection belongs to get_action().
            item.pop("payload", None)
            item.pop("source_url", None)
            result.append(item)
        return result

    async def list_work_intelligence_projection(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        project_id: UUID | str,
        limit: int = 24,
    ) -> dict[str, Any]:
        """Return a bounded, ACL-safe projection for shared Work Intelligence.

        Operations remains authoritative for these facts.  This projection is
        intentionally metadata-only: it never exposes captured source text,
        application messages/payloads, idempotency keys, credentials, receipt
        bodies, or evidence notes to the context compiler.
        """

        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        project_uuid = _as_uuid(project_id, "project_id")
        assert project_uuid is not None
        await self._assert_access(
            session,
            actor,
            project_id=project_uuid,
            permission="read",
        )
        bounded_limit = max(1, min(int(limit or 24), 128))
        opportunities = await self._scalars(
            session,
            select(EngagementOpportunity)
            .where(EngagementOpportunity.project_id == project_uuid, EngagementOpportunity.status != "archived")
            .order_by(EngagementOpportunity.updated_at.desc())
            .limit(bounded_limit),
        )
        actions = await self._scalars(
            session,
            select(ExternalAction)
            .where(ExternalAction.project_id == project_uuid)
            .order_by(ExternalAction.updated_at.desc())
            .limit(bounded_limit),
        )
        opportunity_titles = {item.id: item.title for item in opportunities}
        opportunity_sources = {item.id: item.source_url for item in opportunities}
        opportunity_source_texts = {item.id: item.source_text for item in opportunities}
        missing_opportunity_ids = {
            item.opportunity_id
            for item in actions
            if item.opportunity_id not in opportunity_titles
        }
        if missing_opportunity_ids:
            related = await self._scalars(
                session,
                select(EngagementOpportunity).where(
                    EngagementOpportunity.project_id == project_uuid,
                    EngagementOpportunity.id.in_(missing_opportunity_ids),
                ),
            )
            opportunity_titles.update({item.id: item.title for item in related})
            opportunity_sources.update({item.id: item.source_url for item in related})
            opportunity_source_texts.update({item.id: item.source_text for item in related})

        return {
            "schema_version": "operations-work-projection-v1",
            "project_id": str(project_uuid),
            "opportunities": [
                {
                    "id": str(item.id),
                    "project_id": str(project_uuid),
                    "owner_user_id": str(item.owner_user_id),
                    "title": safe_opportunity_title(
                        item.title,
                        item.source_url,
                        opportunity_source_texts.get(item.id),
                    ),
                    "status": item.status,
                    "source_snapshot_hash": item.source_snapshot_hash,
                    "created_at": item.created_at,
                    "updated_at": item.updated_at,
                }
                for item in opportunities
            ],
            "actions": [
                {
                    "id": str(item.id),
                    "project_id": str(project_uuid),
                    "owner_user_id": str(item.owner_user_id),
                    "opportunity_id": str(item.opportunity_id) if item.opportunity_id else None,
                    "title": (
                        safe_opportunity_title(
                            opportunity_titles.get(item.opportunity_id),
                            opportunity_sources.get(item.opportunity_id),
                            opportunity_source_texts.get(item.opportunity_id),
                        )
                        if item.opportunity_id in opportunity_titles
                        else (
                            f"MediaOps {item.platform} action"
                            if self._is_media_action(item) and item.platform
                            else "Application action"
                        )
                    ),
                    "operation_key": item.action_type,
                    "platform": item.platform,
                    "media_action": self._is_media_action(item),
                    "content_variant_id": (
                        str(item.content_variant_id)
                        if item.content_variant_id is not None
                        else None
                    ),
                    "status": item.status,
                    "version": int(item.version or 1),
                    "action_version": int(item.action_version or 1),
                    "payload_hash": item.payload_hash,
                    "artifact_hashes": list(item.artifact_hashes or []),
                    "created_at": item.created_at,
                    "updated_at": item.updated_at,
                }
                for item in actions
            ],
        }

    async def get_action(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        action_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or action_id is None:
            raise OperationsValidationError("actor and action_id are required")
        action = await self._get_or_404(session, ExternalAction, action_id, "action_id")
        await self._assert_entity_access(session, actor, action, permission="read")
        payload = {**action.to_safe_dict(), **(await action_context(self, session, [action]))[action.id]}
        approvals = await self._scalars(
            session,
            select(ExternalActionApproval)
            .where(ExternalActionApproval.action_id == action.id)
            .order_by(
                ExternalActionApproval.created_at.desc(),
                ExternalActionApproval.id.desc(),
            )
            .limit(_ACTION_APPROVAL_HISTORY_LIMIT + 1),
        )
        attempts = await self._scalars(
            session,
            select(ExternalActionAttempt)
            .where(ExternalActionAttempt.action_id == action.id)
            .order_by(
                ExternalActionAttempt.started_at.desc(),
                ExternalActionAttempt.id.desc(),
            )
            .limit(_ACTION_ATTEMPT_HISTORY_LIMIT + 1),
        )
        receipt = await self._scalar(
            session,
            select(ExternalActionReceipt)
            .where(ExternalActionReceipt.action_id == action.id)
            .order_by(ExternalActionReceipt.created_at.desc())
            .limit(1),
        )
        events = await self._scalars(
            session,
            select(OperationEvent)
            .where(OperationEvent.entity_type == "action", OperationEvent.entity_id == action.id)
            .order_by(OperationEvent.created_at.desc(), OperationEvent.id.desc())
            .limit(_ACTION_TIMELINE_LIMIT + 1),
        )
        approvals_has_more = len(approvals) > _ACTION_APPROVAL_HISTORY_LIMIT
        attempts_has_more = len(attempts) > _ACTION_ATTEMPT_HISTORY_LIMIT
        timeline_has_more = len(events) > _ACTION_TIMELINE_LIMIT
        approvals = approvals[:_ACTION_APPROVAL_HISTORY_LIMIT]
        attempts = attempts[:_ACTION_ATTEMPT_HISTORY_LIMIT]
        # Events are selected newest-first to retain the authority-changing
        # tail, then rendered chronologically for the durable UI timeline.
        events = list(reversed(events[:_ACTION_TIMELINE_LIMIT]))
        payload["approvals"] = [item.to_safe_dict() for item in approvals]
        payload["attempts"] = [item.to_safe_dict() for item in attempts]
        payload["receipt"] = receipt.to_safe_dict() if receipt is not None else None
        payload["timeline"] = [item.to_safe_dict() for item in events]
        payload["history"] = {
            "approvals_has_more": approvals_has_more,
            "attempts_has_more": attempts_has_more,
            "timeline_has_more": timeline_has_more,
            "approval_limit": _ACTION_APPROVAL_HISTORY_LIMIT,
            "attempt_limit": _ACTION_ATTEMPT_HISTORY_LIMIT,
            "timeline_limit": _ACTION_TIMELINE_LIMIT,
        }
        return payload

    async def revise_action(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        action_id: UUID | str | None = None,
        *,
        application_draft_id: UUID | str,
        expected_version: int | None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or action_id is None:
            raise OperationsValidationError("actor and action_id are required")
        action = await self._lock_opportunity_before_action(session, action_id)
        await self._assert_entity_access(session, actor, action, permission="write")
        await self._check_expected_version(action, expected_version)
        if action.status not in {"proposed", "approved", "rejected", "failed"}:
            raise OperationsInvalidTransitionError(
                "action cannot be revised in its current state"
            )
        draft = await self._get_or_404(session, ApplicationDraft, application_draft_id, "application_draft_id")
        opportunity = await self._get_or_404(session, EngagementOpportunity, draft.opportunity_id, "opportunity_id")
        await self._assert_entity_access(session, actor, draft, permission="write")
        if draft.opportunity_id != action.opportunity_id or draft.version <= 0:
            raise OperationsValidationError("draft does not belong to action opportunity")
        # Rebind the proposal to the current provider target whenever it is
        # revised.  This refreshes the immutable snapshot and ensures a stale
        # connection cannot be smuggled through a draft-only revision.
        connection, _bound_draft, _bound_opportunity = await self._load_connection_and_draft(
            session,
            actor,
            connection_id=action.connection_id,
            draft_id=draft.id,
        )
        current_draft = await self._get_or_404(session, ApplicationDraft, action.application_draft_id, "application_draft_id")
        if draft.version <= current_draft.version:
            raise OperationsConflictError("revision must reference a newer application draft version")
        artifact_rows = await self._artifact_rows(
            session,
            actor,
            draft.artifact_version_ids or [],
            project_id=action.project_id,
        )
        artifact_hashes = [str(item.sha256).lower() for item in artifact_rows]
        action_payload = {
            "operation_key": "engagement.submit_application",
            "connection_id": str(action.connection_id),
            "connection": _connection_snapshot(connection),
            "opportunity_id": str(action.opportunity_id),
            "message": draft.message,
            "offered_price": draft.offered_price,
            "currency": draft.currency,
            "delivery_estimate": draft.delivery_estimate,
            "application_draft_id": str(draft.id),
            "draft_version": int(draft.version),
        }
        previous = {
            "action_version": int(action.action_version or 1),
            "payload_hash": action.payload_hash,
            "application_draft_id": str(action.application_draft_id),
        }
        action.application_draft_id = draft.id
        action.application_draft_version = int(draft.version)
        action.source_url = sanitize_source_url(opportunity.source_url)
        action.source_snapshot_hash = opportunity.source_snapshot_hash
        action.payload_json = action_payload
        action.payload_hash = sha256_json(action_payload)
        action.artifact_hashes = artifact_hashes
        action.action_version = int(action.action_version or 1) + 1
        action.version = int(action.version or 1) + 1
        action.status = "proposed"
        # Keep the decision history immutable and add an explicit invalidation
        # row rather than deleting or silently overwriting prior approvals.
        prior_approvals = await self._scalars(
            session,
            select(ExternalActionApproval).where(
                ExternalActionApproval.action_id == action.id,
                ExternalActionApproval.action_version == previous["action_version"],
                ExternalActionApproval.decision == "approved",
            ),
        )
        # Approval rows are append-only.  Preserve each original human
        # decision and append an invalidation marker bound to the exact old
        # version/hash instead of rewriting history in place.
        for approval in prior_approvals:
            session.add(
                ExternalActionApproval(
                    action_id=action.id,
                    owner_user_id=action.owner_user_id,
                    action_version=approval.action_version,
                    payload_hash=approval.payload_hash,
                    artifact_hashes=list(approval.artifact_hashes or []),
                    decision="invalidated",
                    reason="proposal revised",
                    decided_by=_actor_id(actor),
                )
            )
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type="action.revised",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={
                "previous": previous,
                "action_version": action.action_version,
                "version": action.version,
                "payload_hash": action.payload_hash,
                "invalidated_approval_count": len(prior_approvals),
            },
        )
        await self._flush_commit(session)
        return await self.get_action(session, actor, action.id)

    async def _decision(
        self,
        session: Any,
        actor: Any,
        action_id: UUID | str,
        *,
        decision: str,
        expected_version: int | None,
        action_version: int | None = None,
        payload_hash_value: str | None = None,
        artifact_hashes: Sequence[Any] | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        await self._assert_human(actor)
        action = await self._lock_opportunity_before_action(session, action_id)
        await self._assert_entity_access(session, actor, action, permission="write")
        await self._check_expected_version(action, expected_version)
        # MediaOps proposals are bound to immutable variant/revision rows and
        # a canonical typed payload.  Re-check the binding before accepting a
        # human decision so a stale/tampered row cannot become executable.
        if getattr(action, "legacy_evidence_incomplete", False):
            raise OperationsConflictError("legacy_provider_evidence_incomplete")
        await self._assert_media_action_integrity(session, actor, action)
        if decision == "approved" and action.action_type == "engagement.submit_application":
            connection = await session.get(ExternalConnection, action.connection_id)
            opportunity = await session.get(EngagementOpportunity, action.opportunity_id, with_for_update=True)
            if opportunity is not None and opportunity.status == "archived":
                raise OperationsConflictError("アーカイブされた案件のアクションは承認できません")
            await self._assert_application_approvable(session, connection, opportunity, action)
        expected_action_version = int(action.action_version or 1)
        if action_version is not None and int(action_version) != expected_action_version:
            raise OperationsStaleVersionError("action_version does not match current proposal")
        exact_hash = str(payload_hash_value or action.payload_hash).strip().lower()
        if exact_hash != action.payload_hash:
            raise OperationsConflictError("payload_hash does not match current proposal")
        exact_artifacts = _hash_list(artifact_hashes if artifact_hashes is not None else action.artifact_hashes)
        if exact_artifacts != list(action.artifact_hashes or []):
            raise OperationsConflictError("artifact_hashes do not match current proposal")
        if decision == "approved":
            await self._assert_no_unknown_media_provider_replay(session, action)
            if action.status not in {"proposed", "rejected", "failed"}:
                raise OperationsInvalidTransitionError("action cannot be approved in its current state")
            next_status = "approved"
        else:
            if action.status not in {"proposed", "approved"}:
                raise OperationsInvalidTransitionError("action cannot be rejected in its current state")
            next_status = "rejected"
        approval = ExternalActionApproval(
            action_id=action.id,
            owner_user_id=action.owner_user_id,
            action_version=expected_action_version,
            payload_hash=exact_hash,
            artifact_hashes=exact_artifacts,
            decision=decision,
            reason=_text(reason, "reason", max_bytes=4_000),
            decided_by=_actor_id(actor),
        )
        session.add(approval)
        action.status = next_status
        action.version = int(action.version or 1) + 1
        if action.action_type == "engagement.submit_application" and action.opportunity_id is not None:
            opportunity = await session.get(EngagementOpportunity, action.opportunity_id)
            if opportunity is not None:
                metadata = dict(opportunity.metadata_json or {})
                metadata["external_action_id"] = str(action.id)
                metadata["external_action_status"] = next_status
                if decision == "approved":
                    metadata["screening_status"] = "application_approved"
                    metadata["screening_reason"] = self._application_approved_reason()
                else:
                    metadata["screening_status"] = "rejected"
                    metadata["screening_reason"] = "今回は見送り"
                opportunity.metadata_json = metadata
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type=f"action.{decision}",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={
                "action_version": expected_action_version,
                "version": action.version,
                "payload_hash": exact_hash,
                "artifact_hashes": exact_artifacts,
            },
        )
        await self._flush_commit(session)
        return await self.get_action(session, actor, action.id)

    async def approve_action(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        action_id: UUID | str | None = None,
        *,
        expected_version: int | None,
        action_version: int | None = None,
        payload_hash: str | None = None,
        artifact_hashes: Sequence[Any] | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        if actor is None or action_id is None:
            raise OperationsValidationError("actor and action_id are required")
        return await self._decision(
            self._resolve_session(session),
            actor,
            action_id,
            decision="approved",
            expected_version=expected_version,
            action_version=action_version,
            payload_hash_value=payload_hash,
            artifact_hashes=artifact_hashes,
            reason=reason,
        )

    approve = approve_action

    async def reject_action(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        action_id: UUID | str | None = None,
        *,
        expected_version: int | None,
        action_version: int | None = None,
        payload_hash: str | None = None,
        artifact_hashes: Sequence[Any] | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        if actor is None or action_id is None:
            raise OperationsValidationError("actor and action_id are required")
        return await self._decision(
            self._resolve_session(session),
            actor,
            action_id,
            decision="rejected",
            expected_version=expected_version,
            action_version=action_version,
            payload_hash_value=payload_hash,
            artifact_hashes=artifact_hashes,
            reason=reason,
        )

    reject = reject_action

    async def _current_valid_approval(self, session: Any, action: ExternalAction) -> ExternalActionApproval | None:
        decision = await self._scalar(
            session,
            select(ExternalActionApproval)
            .where(
                ExternalActionApproval.action_id == action.id,
                ExternalActionApproval.action_version == int(action.action_version or 1),
                ExternalActionApproval.payload_hash == action.payload_hash,
            )
            .order_by(ExternalActionApproval.created_at.desc(),
                (ExternalActionApproval.decision != "approved").desc(), ExternalActionApproval.id.desc())
            .limit(1),
        )
        return decision if decision is not None and decision.decision == "approved" else None

    async def _invoke_provider_adapter(
        self,
        session: Any,
        action: ExternalAction,
        attempt: ExternalActionAttempt,
    ) -> Any:
        """Invoke an explicitly injected provider adapter with safe fields.

        The production service has no adapter registered until a provider
        contract is verified.  Tests may inject a deterministic adapter to
        exercise receipt/timeout semantics without making a network request.
        The request deliberately excludes credentials, local paths and raw
        connection metadata.
        """

        adapter = self.provider_adapter
        if adapter is None:
            raise OperationsInvalidTransitionError(
                "provider adapter execution is unavailable"
            )
        internal = getattr(adapter, "execute_internal", None)
        if callable(internal):
            value = internal(session=session, action=action, attempt=attempt)
            return await value if isawaitable(value) else value
        method = getattr(adapter, "execute", None) or getattr(adapter, "submit", None)
        if not callable(method):
            raise OperationsInvalidTransitionError(
                "provider adapter execution is unavailable"
            )
        raw = action.payload_json if isinstance(action.payload_json, Mapping) else {}
        safe_request = {
            "action_id": str(action.id),
            "action_type": action.action_type,
            "platform": action.platform,
            "payload": raw.get("payload") if isinstance(raw.get("payload"), Mapping) else {},
            "execution_key": getattr(action, "execution_key", None) or action.idempotency_key,
            "idempotency_key": action.idempotency_key,
            "adapter_key": getattr(action, "adapter_key", None),
            "adapter_version": getattr(action, "adapter_version", None),
            "attempt_id": str(attempt.id),
        }
        value = method(**safe_request)
        return await value if isawaitable(value) else value

    @staticmethod
    def _provider_result_projection(value: Any) -> dict[str, Any]:
        """Whitelist a provider result before it reaches receipt columns."""

        if not isinstance(value, Mapping):
            raise OperationsValidationError("provider adapter returned an invalid result")
        rendered_status = str(value.get("status") or value.get("outcome") or "").strip().lower()
        aliases = {
            "success": "succeeded",
            "ok": "succeeded",
            "confirmed": "succeeded",
            "failure": "failed",
            "error": "failed",
            "ambiguous": "uncertain",
            "timeout": "uncertain",
        }
        rendered_status = aliases.get(rendered_status, rendered_status)
        if rendered_status not in {"succeeded", "failed", "uncertain"}:
            raise OperationsValidationError("provider adapter returned an invalid status")
        result: dict[str, Any] = {"status": rendered_status}
        for key, label, limit in (
            ("provider_attempt_ref", "provider_attempt_ref", 255),
            ("provider_receipt_ref", "provider_receipt_ref", 255),
            ("remote_resource_id", "remote_resource_id", 255),
            ("remote_status", "remote_status", 64),
            ("result_summary", "result_summary", 8_000),
            ("evidence_note", "evidence_note", 8_000),
            ("error_message", "error_message", 4_000),
            ("confirmation_level", "confirmation_level", 32),
        ):
            if key in value:
                result[key] = _text(value.get(key), label, max_bytes=limit)
        if "remote_url" in value:
            result["remote_url"] = _validated_external_url(value.get("remote_url"), "remote_url")
        if "provider_observed_at" in value:
            result["provider_observed_at"] = _parse_datetime(value.get("provider_observed_at"))
        evidence = value.get("evidence_artifact_ids", [])
        if evidence is None:
            evidence = []
        if isinstance(evidence, (str, bytes)) or not isinstance(evidence, Sequence):
            raise OperationsValidationError("provider evidence_artifact_ids must be a list")
        result["evidence_artifact_ids"] = list(evidence)
        return result

    async def _mark_provider_attempt_uncertain(
        self,
        session: Any,
        actor: Any,
        action: ExternalAction,
        attempt: ExternalActionAttempt,
        *,
        note: str,
        expected_version: int | None = None,
    ) -> None:
        """Persist an ambiguous provider outcome without retrying it."""

        expected = expected_version if expected_version is not None else int(action.version or 1)
        claimed = await self._execute(session, update(ExternalAction).where(
            ExternalAction.id == action.id, ExternalAction.version == expected,
            ExternalAction.status == "attempting",
        ).values(status="uncertain", version=ExternalAction.version + 1).execution_options(synchronize_session=False))
        if claimed.rowcount != 1:
            return
        await session.refresh(action)
        attempt.status = "uncertain"
        attempt.error_message = "provider execution outcome is ambiguous"
        attempt.evidence_note = _text(note, "evidence_note", max_bytes=8_000)
        attempt.finished_at = attempt.finished_at or datetime.utcnow()
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type="action.attempt.uncertain",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={
                "attempt_id": str(attempt.id),
                "execution_mode": "provider",
                "action_version": int(action.action_version or 1),
                "version": int(action.version or 1),
            },
        )
        await self._flush_commit(session)

    async def create_attempt(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        action_id: UUID | str | None = None,
        *,
        expected_version: int | None,
        provider_attempt_ref: str | None = None,
        executor_type: str = "manual",
        execution_mode: str | None = None,
        execution_key: str | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or action_id is None:
            raise OperationsValidationError("actor and action_id are required")
        await self._assert_human(actor)
        executor_value = str(executor_type or "manual").strip().lower()
        if executor_value not in {"manual", "provider"}:
            raise OperationsValidationError("executor_type must be manual or provider")
        requested_mode = _normalize_media_execution_mode(
            execution_mode or executor_value,
        )
        action = await self._get_or_404(session, ExternalAction, action_id, "action_id", for_update=True)
        await self._assert_entity_access(session, actor, action, permission="write")
        if getattr(action, "browser_preparation_id", None) is not None:
            raise OperationsInvalidTransitionError("browser preparation cannot become a publication attempt; final confirmation remains manual")
        publication_budget = await self._lock_media_publication_budget(session, actor, action)
        if publication_budget is not None:
            await session.refresh(action)
        if getattr(action, "legacy_evidence_incomplete", False):
            raise OperationsConflictError("legacy_provider_evidence_incomplete")
        await self._check_expected_version(action, expected_version)
        await self._assert_media_action_integrity(session, actor, action)
        raw_payload = action.payload_json if isinstance(action.payload_json, Mapping) else {}
        action_mode = _normalize_media_execution_mode(
            getattr(action, "execution_mode", None) or raw_payload.get("execution_mode", "manual")
        )
        await self._assert_no_unknown_media_provider_replay(session, action)
        if requested_mode != action_mode or executor_value != action_mode:
            raise OperationsConflictError(
                "attempt execution mode does not match the approved action"
            )
        connection = await self._get_or_404(
            session,
            ExternalConnection,
            action.connection_id,
            "connection_id",
        )
        await self._assert_entity_access(session, actor, connection, permission="write")
        action_payload = action.payload_json if isinstance(action.payload_json, Mapping) else {}
        stored_connection_snapshot = action_payload.get("connection")
        if not isinstance(stored_connection_snapshot, Mapping):
            stored_connection_snapshot = {}
        if not _connection_target_matches(stored_connection_snapshot, connection):
            raise OperationsConflictError(
                "connection target changed since proposal; revise the action before attempting"
            )
        if action.status == "uncertain":
            raise OperationsInvalidTransitionError("uncertain actions require explicit reconcile before retry")
        if action.status != "approved":
            raise OperationsInvalidTransitionError("a current human approval is required before attempting")
        approval = await self._current_valid_approval(session, action)
        if approval is None or list(approval.artifact_hashes or []) != list(action.artifact_hashes or []):
            raise OperationsInvalidTransitionError("current approval is missing or does not match action evidence")
        running = await self._scalar(
            session,
            select(ExternalActionAttempt)
            .where(ExternalActionAttempt.action_id == action.id, ExternalActionAttempt.status == "running")
            .limit(1),
        )
        if running is not None:
            raise OperationsConflictError("an action attempt is already running")
        action_execution_key = getattr(action, "execution_key", None) or raw_payload.get("execution_key")
        if action_mode == "provider":
            if self.provider_adapter is None:
                # No provider adapter in this checkout has a verified
                # private/draft contract.  Keep the boundary fail-closed and
                # avoid creating an attempt that could be mistaken for a
                # network submission.
                raise OperationsInvalidTransitionError(
                    "provider adapter execution is unavailable; use the manual adapter"
                )
            if execution_key is not None and _text(execution_key, "execution_key", max_bytes=255) != action_execution_key:
                raise OperationsConflictError("execution_key does not match the approved action")
        attempt = ExternalActionAttempt(
            action_id=action.id,
            owner_user_id=action.owner_user_id,
            action_version=int(action.action_version or 1),
            executor_type=action_mode,
            execution_mode=action_mode,
            status="running",
            provider_attempt_ref=_text(provider_attempt_ref, "provider_attempt_ref", max_bytes=255),
            execution_key=(
                _text(execution_key or action_execution_key, "execution_key", max_bytes=255)
                if execution_key is not None
                else (action_execution_key if action_mode == "provider" else None)
            ),
            provider_key=(action.platform if action_mode == "provider" else None),
            provider_adapter_key=(getattr(action, "adapter_key", None) if action_mode == "provider" else None),
            provider_adapter_version=(getattr(action, "adapter_version", None) if action_mode == "provider" else None),
            capability_snapshot_id=(getattr(action, "capability_snapshot_id", None) if action_mode == "provider" else None),
            capability_snapshot_hash=(getattr(action, "capability_snapshot_hash", None) if action_mode == "provider" else None),
            credential_state_hash=(getattr(action, "credential_state_hash", None) if action_mode == "provider" else None),
            provider_lease_expires_at=(datetime.utcnow() + timedelta(minutes=15) if action_mode == "provider" else None),
            created_by=_actor_id(actor),
        )
        if publication_budget is not None:
            await self._claim_media_publication(session, action, publication_budget)
        session.add(attempt)
        if publication_budget is None:
            action.status = "attempting"
            action.version = int(action.version or 1) + 1
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type="action.attempt.started",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={"attempt_id": str(attempt.id), "action_version": attempt.action_version, "version": action.version},
        )
        if publication_budget is not None:
            await self._record_publication_reservation(session, actor, action, attempt, publication_budget)
        await self._flush_commit(session)
        if action_mode == "provider":
            provider_fence_version = int(action.version or 1)
            # Re-read every immutable authority binding after the durable
            # attempt intent is committed and immediately before invoking the
            # adapter.  Approval/capability/credential changes in the small
            # interval after the initial gate therefore fail closed rather
            # than turning a stale intent into a provider write.
            try:
                action = await self._get_or_404(
                    session,
                    ExternalAction,
                    action.id,
                    "action_id",
                    for_update=True,
                )
                attempt = await self._get_or_404(
                    session,
                    ExternalActionAttempt,
                    attempt.id,
                    "attempt_id",
                    for_update=True,
                )
                if (
                    action.status != "attempting"
                    or int(action.action_version or 0)
                    != int(attempt.action_version or 0)
                    or _normalize_media_execution_mode(
                        getattr(action, "execution_mode", None)
                        or "manual"
                    )
                    != "provider"
                    or attempt.executor_type != "provider"
                    or getattr(attempt, "execution_mode", None) != "provider"
                ):
                    raise OperationsConflictError(
                        "approved action changed before provider invocation"
                    )
                approval = await self._current_valid_approval(session, action)
                if approval is None or list(approval.artifact_hashes or []) != list(
                    action.artifact_hashes or []
                ):
                    raise OperationsInvalidTransitionError(
                        "human approval changed before provider invocation"
                    )
                await self._assert_media_action_integrity(
                    session,
                    actor,
                    action,
                    require_readiness=True,
                )
            except Exception:
                await self._mark_provider_attempt_uncertain(
                    session,
                    actor,
                    action,
                    attempt,
                    expected_version=provider_fence_version,
                    note="provider authority changed before adapter invocation",
                )
                provider_preflight_ok = False
            else:
                provider_preflight_ok = True
            if not provider_preflight_ok:
                refreshed_attempt = await self._get_or_404(
                    session,
                    ExternalActionAttempt,
                    attempt.id,
                    "attempt_id",
                )
                return refreshed_attempt.to_safe_dict()
            try:
                provider_result = self._provider_result_projection(
                    await self._invoke_provider_adapter(session, action, attempt)
                )
            except OperationsInvalidTransitionError:
                # The adapter disappeared or was removed from the registry
                # after the durable intent was written.  This is not a safe
                # retry; mark the attempt ambiguous and require reconcile.
                await self._mark_provider_attempt_uncertain(
                    session,
                    actor,
                    action,
                    attempt,
                    expected_version=provider_fence_version,
                    note="provider adapter is unavailable after intent commit",
                )
            except Exception:
                # Any transport/provider exception may have reached the
                # remote service.  Never retry blindly; record uncertainty
                # without persisting exception text or raw responses.
                await self._mark_provider_attempt_uncertain(
                    session,
                    actor,
                    action,
                    attempt,
                    expected_version=provider_fence_version,
                    note="provider adapter outcome could not be confirmed",
                )
            else:
                if provider_result.get("provider_attempt_ref"):
                    attempt.provider_attempt_ref = provider_result["provider_attempt_ref"]
                if provider_result["status"] == "uncertain":
                    await self._mark_provider_attempt_uncertain(
                        session,
                        actor,
                        action,
                        attempt,
                        expected_version=provider_fence_version,
                        note=str(provider_result.get("evidence_note") or provider_result.get("result_summary") or "provider outcome is ambiguous"),
                    )
                elif provider_result["status"] == "succeeded" and not _has_provider_success_evidence(
                    provider_receipt_ref=provider_result.get("provider_receipt_ref"),
                    remote_resource_id=provider_result.get("remote_resource_id"),
                    remote_status=provider_result.get("remote_status"),
                    provider_observed_at=provider_result.get("provider_observed_at"),
                    evidence_artifact_ids=provider_result.get("evidence_artifact_ids", []),
                    evidence_note=provider_result.get("evidence_note"),
                ):
                    # A provider adapter that returns only a success label (or
                    # a free-form summary) has not supplied a durable receipt or
                    # remote postcondition.  Keep the intent ambiguous and
                    # require explicit reconcile; do not mint a success row.
                    await self._mark_provider_attempt_uncertain(
                        session,
                        actor,
                        action,
                        attempt,
                        expected_version=provider_fence_version,
                        note="provider success lacked a receipt or bounded remote postcondition",
                    )
                else:
                    try:
                        await self.complete_attempt(
                            session,
                            actor,
                            action.id,
                            attempt.id,
                            status=provider_result["status"],
                            expected_version=int(action.version or 1),
                            evidence_artifact_ids=provider_result.get("evidence_artifact_ids", []),
                            provider_receipt_ref=provider_result.get("provider_receipt_ref"),
                            result_summary=provider_result.get("result_summary"),
                            remote_resource_id=provider_result.get("remote_resource_id"),
                            remote_url=provider_result.get("remote_url"),
                            remote_status=provider_result.get("remote_status"),
                            provider_observed_at=provider_result.get("provider_observed_at"),
                            evidence_note=provider_result.get("evidence_note"),
                            # A provider adapter result is a machine-confirmed
                            # receipt unless it explicitly supplies another
                            # closed confirmation level; never label it as the
                            # human-only default by accident.
                            confirmation_level=(
                                provider_result.get("confirmation_level")
                                or "provider_confirmed"
                            ),
                            error_message=provider_result.get("error_message"),
                            _provider_confirmation_token=_PROVIDER_ADAPTER_CONFIRMATION_TOKEN,
                        )
                    except Exception:
                        # The durable intent has already been committed.  Any
                        # failed confirmation/authority check is therefore
                        # ambiguous rather than safely retryable.
                        await self._mark_provider_attempt_uncertain(
                            session,
                            actor,
                            action,
                            attempt,
                            expected_version=provider_fence_version,
                            note="provider result could not be confirmed",
                        )
            refreshed_attempt = await self._get_or_404(
                session,
                ExternalActionAttempt,
                attempt.id,
                "attempt_id",
            )
            return refreshed_attempt.to_safe_dict()
        return attempt.to_safe_dict()

    start_attempt = create_attempt

    async def _validate_evidence_artifacts(
        self,
        session: Any,
        actor: Any,
        artifact_ids: Sequence[Any] | None,
        *,
        project_id: UUID | None,
    ) -> list[UUID]:
        rows = await self._artifact_rows(session, actor, artifact_ids or [], project_id=project_id)
        return [row.id for row in rows]

    async def complete_attempt(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        action_id: UUID | str | None = None,
        attempt_id: UUID | str | None = None,
        *,
        status: str,
        expected_version: int | None,
        evidence_artifact_ids: Sequence[Any] | None = None,
        provider_receipt_ref: str | None = None,
        result_summary: str | None = None,
        remote_resource_id: str | None = None,
        remote_url: str | None = None,
        remote_status: str | None = None,
        provider_observed_at: datetime | str | None = None,
        evidence_note: str | None = None,
        confirmation_level: str | None = None,
        error_message: str | None = None,
        _provider_confirmation_token: object | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or action_id is None or attempt_id is None:
            raise OperationsValidationError("actor, action_id and attempt_id are required")
        await self._assert_human(actor)
        action = await self._get_or_404(session, ExternalAction, action_id, "action_id", for_update=True)
        await session.refresh(action)
        await self._assert_entity_access(session, actor, action, permission="write")
        if getattr(action, "legacy_evidence_incomplete", False):
            raise OperationsConflictError("legacy_provider_evidence_incomplete")
        await self._check_expected_version(action, expected_version)
        await self._assert_media_action_integrity(session, actor, action)
        attempt = await self._get_or_404(session, ExternalActionAttempt, attempt_id, "attempt_id", for_update=True)
        if attempt.action_id != action.id:
            raise OperationsValidationError("attempt does not belong to action")
        if getattr(attempt, "legacy_evidence_incomplete", False):
            raise OperationsConflictError("legacy_provider_evidence_incomplete")
        action_mode = _normalize_media_execution_mode(
            getattr(action, "execution_mode", None)
            or (
                action.payload_json.get("execution_mode", "manual")
                if isinstance(action.payload_json, Mapping)
                else "manual"
            )
        )
        if action_mode == "provider":
            if _provider_confirmation_token is not _PROVIDER_ADAPTER_CONFIRMATION_TOKEN:
                raise OperationsInvalidTransitionError("provider attempts can only be completed by the trusted adapter")
            if attempt.executor_type != "provider" or getattr(attempt, "execution_mode", None) != "provider":
                raise OperationsConflictError("provider attempt execution metadata is stale")
            if (
                getattr(attempt, "capability_snapshot_id", None) != getattr(action, "capability_snapshot_id", None)
                or str(getattr(attempt, "capability_snapshot_hash", "") or "") != str(getattr(action, "capability_snapshot_hash", "") or "")
                or str(getattr(attempt, "provider_adapter_key", "") or "") != str(getattr(action, "adapter_key", "") or "")
                or str(getattr(attempt, "provider_adapter_version", "") or "") != str(getattr(action, "adapter_version", "") or "")
            ):
                raise OperationsConflictError("provider attempt authority changed after execution")
        if attempt.status != "running":
            raise OperationsInvalidTransitionError("attempt has already been completed")
        if int(attempt.action_version or 0) != int(action.action_version or 0):
            raise OperationsStaleVersionError("attempt action_version is stale")
        normalized_status = str(status or "").strip().lower()
        if normalized_status in {"success", "succeeded"}:
            normalized_status = "succeeded"
        if normalized_status not in {"succeeded", "failed", "uncertain"}:
            raise OperationsValidationError("status must be succeeded, failed, or uncertain")
        if action.status == "uncertain":
            # A direct completion can never turn an uncertain action into a
            # success/failure; use reconcile() with explicit evidence.
            raise OperationsInvalidTransitionError("uncertain actions require explicit reconcile")
        evidence_ids = await self._validate_evidence_artifacts(
            session,
            actor,
            evidence_artifact_ids,
            project_id=action.project_id,
        )
        if normalized_status == "uncertain" and not evidence_ids and not (evidence_note or result_summary or error_message):
            raise OperationsValidationError("uncertain completion requires an evidence note or artifact")
        # Keep authority/prerequisite checks ahead of URL parsing while still
        # validating before the first action/attempt mutation or receipt.
        remote_url_value = _validated_external_url(remote_url, "remote_url")
        # Normalize every value that can be persisted before mutating either
        # the action or attempt.  Callers may catch a validation exception and
        # commit the same session, so no partial transition may remain dirty.
        result_summary_value = _text(result_summary, "result_summary", max_bytes=8_000)
        evidence_note_value = _text(evidence_note, "evidence_note", max_bytes=8_000)
        error_message_value = _text(error_message, "error_message", max_bytes=4_000)
        provider_receipt_ref_value: str | None = None
        remote_resource_id_value: str | None = None
        remote_status_value: str | None = None
        provider_observed_at_value: datetime | None = None
        confirmation_level_value: str | None = None
        if normalized_status == "succeeded":
            provider_receipt_ref_value = _text(
                provider_receipt_ref,
                "provider_receipt_ref",
                max_bytes=255,
            )
            remote_resource_id_value = _text(
                remote_resource_id,
                "remote_resource_id",
                max_bytes=255,
            )
            remote_status_value = _text(remote_status, "remote_status", max_bytes=64)
            provider_observed_at_value = _parse_datetime(provider_observed_at)
            confirmation_level_value = _normalize_confirmation_level(confirmation_level)
            provider_adapter_confirmed = (
                _provider_confirmation_token is _PROVIDER_ADAPTER_CONFIRMATION_TOKEN
            )
            if action_mode == "provider":
                # Direct human/API completion must never assert that a
                # provider write succeeded.  Only the internal adapter path
                # receives the opaque confirmation sentinel.
                if not provider_adapter_confirmed:
                    raise OperationsInvalidTransitionError(
                        "provider success must be confirmed by the provider adapter"
                    )
                if not _has_provider_success_evidence(
                    provider_receipt_ref=provider_receipt_ref_value,
                    remote_resource_id=remote_resource_id_value,
                    remote_status=remote_status_value,
                    provider_observed_at=provider_observed_at_value,
                    evidence_artifact_ids=evidence_ids,
                    evidence_note=evidence_note_value,
                ):
                    raise OperationsInvalidTransitionError(
                        "provider success requires a receipt or bounded remote postcondition"
                    )
                # ``None`` means the adapter used the default.  The default
                # for a provider result is machine confirmation, while an
                # explicit human label is never accepted on this path.
                if confirmation_level is None:
                    confirmation_level_value = "provider_confirmed"
                elif confirmation_level_value not in {"provider_confirmed", "reconciled"}:
                    raise OperationsInvalidTransitionError(
                        "provider success requires provider_confirmed or reconciled evidence"
                    )
            elif confirmation_level is not None and confirmation_level_value != "human_confirmed":
                # Manual completion may carry only the human confirmation
                # level.  Reconciled/provider labels are reserved for the
                # explicit reconcile or provider-adapter paths.
                raise OperationsInvalidTransitionError(
                    "manual completion may only use human_confirmed"
                )
        negative_evidence = None
        if normalized_status == "failed":
            negative_evidence = await self._media_not_submitted_evidence(
                session, actor, action, provider_receipt_ref=provider_receipt_ref,
                remote_resource_id=remote_resource_id, remote_status=remote_status,
                provider_observed_at=provider_observed_at, evidence_note=evidence_note_value)
            budget = await self._lock_media_publication_budget(session, actor, action)
            if budget is not None and budget[2] is not None and negative_evidence is None:
                # Failure alone cannot establish that a remote write did not
                # happen. Keep the durable slot and use the existing reconcile UI.
                normalized_status = "uncertain"
        now = datetime.utcnow()
        attempt.status = normalized_status
        attempt.evidence_artifact_ids = [str(item) for item in evidence_ids]
        attempt.result_summary = result_summary_value
        attempt.evidence_note = evidence_note_value
        attempt.error_message = error_message_value
        attempt.finished_at = now
        action.status = normalized_status
        action.version = int(action.version or 1) + 1
        receipt = None
        if normalized_status == "succeeded":
            receipt = ExternalActionReceipt(
                action_id=action.id,
                attempt_id=attempt.id,
                owner_user_id=action.owner_user_id,
                action_version=int(action.action_version or 1),
                provider_receipt_ref=provider_receipt_ref_value,
                remote_resource_id=remote_resource_id_value,
                remote_url=remote_url_value,
                remote_status=remote_status_value,
                provider_observed_at=provider_observed_at_value,
                evidence_note=evidence_note_value,
                confirmation_level=confirmation_level_value,
                evidence_artifact_ids=[str(item) for item in evidence_ids],
            )
            session.add(receipt)
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type=f"action.attempt.{normalized_status}",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={
                "attempt_id": str(attempt.id),
                "status": normalized_status,
                "action_version": action.action_version,
                "version": action.version,
                "evidence_artifact_ids": [str(item) for item in evidence_ids],
                "receipt_id": str(receipt.id) if receipt is not None else None,
            },
        )
        if receipt is not None:
            await self._event(
                session,
                actor=actor,
                entity_type="action",
                entity_id=action.id,
                event_type="action.receipt.created",
                owner_user_id=action.owner_user_id,
                project_id=action.project_id,
                payload={
                    "attempt_id": str(attempt.id),
                    "receipt_id": str(receipt.id),
                    "action_version": action.action_version,
                    "confirmation_level": receipt.confirmation_level,
                },
            )
        if negative_evidence is not None:
            await self._record_media_not_submitted(session, actor, action, attempt, negative_evidence)
        await self._flush_commit(session)
        return await self.get_action(session, actor, action.id)

    finish_attempt = complete_attempt
    complete_action_attempt = complete_attempt

    async def reconcile_action(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        action_id: UUID | str | None = None,
        *,
        outcome: str,
        expected_version: int | None,
        evidence_artifact_ids: Sequence[Any],
        provider_receipt_ref: str | None = None,
        result_summary: str | None = None,
        remote_resource_id: str | None = None,
        remote_url: str | None = None,
        remote_status: str | None = None,
        provider_observed_at: datetime | str | None = None,
        evidence_note: str | None = None,
        confirmation_level: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None or action_id is None:
            raise OperationsValidationError("actor and action_id are required")
        await self._assert_human(actor)
        action = await self._get_or_404(session, ExternalAction, action_id, "action_id", for_update=True)
        await self._assert_entity_access(session, actor, action, permission="write")
        await self._check_expected_version(action, expected_version)
        await self._assert_media_action_integrity(session, actor, action)
        publication_budget = await self._lock_media_publication_budget(session, actor, action)
        historical_publication_failure = (
            action.status == "failed" and publication_budget is not None and publication_budget[2] is not None
        )
        if action.status != "uncertain" and not historical_publication_failure:
            raise OperationsInvalidTransitionError("only uncertain actions can be reconciled")
        if getattr(action, "legacy_evidence_incomplete", False):
            raise OperationsConflictError("legacy_provider_evidence_incomplete")
        normalized = str(outcome or "").strip().lower()
        if normalized in {"success", "succeeded", "confirmed_remote", "confirmed", "remote_confirmed"}:
            normalized = "succeeded"
        elif normalized in {"not_submitted", "duplicate", "failed", "failure"}:
            normalized = "failed"
        if normalized not in {"succeeded", "failed"}:
            raise OperationsValidationError("outcome must be succeeded or failed")
        evidence_ids = await self._validate_evidence_artifacts(
            session,
            actor,
            evidence_artifact_ids,
            project_id=action.project_id,
        )
        if not evidence_ids and not (evidence_note or reason):
            raise OperationsValidationError("reconcile requires an evidence artifact or evidence note")
        attempts = await self._scalars(
            session,
            select(ExternalActionAttempt)
            .where(ExternalActionAttempt.action_id == action.id)
            .order_by(ExternalActionAttempt.started_at.desc()),
        )
        unresolved = next((item for item in attempts if item.status == "uncertain" or (historical_publication_failure and item.status == "failed")), None)
        if unresolved is None:
            raise OperationsInvalidTransitionError("no uncertain attempt is available for reconcile")
        if getattr(unresolved, "legacy_evidence_incomplete", False):
            raise OperationsConflictError("legacy_provider_evidence_incomplete")
        action_mode = _normalize_media_execution_mode(
            getattr(action, "execution_mode", None)
            or (
                action.payload_json.get("execution_mode", "manual")
                if isinstance(action.payload_json, Mapping)
                else "manual"
            )
        )
        if action_mode == "provider" and self._is_media_action(action) and normalized == "failed":
            # Neither absence of a receipt nor an operator's note can prove a
            # create request did not take effect. Current X/YouTube contracts
            # provide no authoritative negative lookup for an unknown create.
            raise OperationsInvalidTransitionError(
                "unknown provider publication cannot be reconciled as failed; use receipt recovery or positive remote evidence"
            )
        if action_mode == "provider" and (
            unresolved.executor_type != "provider"
            or getattr(unresolved, "execution_mode", None) != "provider"
            or getattr(unresolved, "capability_snapshot_id", None) != getattr(action, "capability_snapshot_id", None)
            or str(getattr(unresolved, "capability_snapshot_hash", "") or "") != str(getattr(action, "capability_snapshot_hash", "") or "")
            or str(getattr(unresolved, "provider_key", "") or "") != str(getattr(action, "platform", "") or "")
            or str(getattr(unresolved, "provider_adapter_key", "") or "") != str(getattr(action, "adapter_key", "") or "")
            or str(getattr(unresolved, "provider_adapter_version", "") or "") != str(getattr(action, "adapter_version", "") or "")
            or str(getattr(unresolved, "credential_state_hash", "") or "") != str(getattr(action, "credential_state_hash", "") or "")
            or str(getattr(unresolved, "execution_key", "") or "") != str(getattr(action, "execution_key", "") or "")
        ):
            raise OperationsConflictError("provider attempt authority changed before reconcile")
        # Keep authority/prerequisite checks ahead of URL parsing while still
        # rejecting before mutating the unresolved attempt/action or creating
        # a receipt.
        remote_url_value = _validated_external_url(remote_url, "remote_url")
        # As with direct completion, normalize every persisted selected-path
        # field before touching the unresolved attempt or action.  A caller
        # that catches an exception and commits this session must observe no
        # partial reconciliation.
        result_summary_value = _text(result_summary, "result_summary", max_bytes=8_000)
        note_input = evidence_note if evidence_note not in (None, "") else reason
        evidence_note_value = _text(note_input, "evidence_note", max_bytes=8_000)
        reason_value = _text(reason, "reason", max_bytes=4_000)
        provider_receipt_ref_value: str | None = None
        remote_resource_id_value: str | None = None
        remote_status_value: str | None = None
        provider_observed_at_value: datetime | None = None
        confirmation_level_value: str | None = None
        if normalized == "succeeded":
            provider_receipt_ref_value = _text(
                provider_receipt_ref,
                "provider_receipt_ref",
                max_bytes=255,
            )
            remote_resource_id_value = _text(
                remote_resource_id,
                "remote_resource_id",
                max_bytes=255,
            )
            remote_status_value = _text(remote_status, "remote_status", max_bytes=64)
            provider_observed_at_value = _parse_datetime(provider_observed_at)
            confirmation_level_value = _normalize_confirmation_level(
                confirmation_level or "reconciled"
            )
            if action_mode == "provider":
                # Reconciliation is the human path for an ambiguous provider
                # outcome.  It must carry a real provider receipt or a remote
                # resource paired with bounded evidence/postcondition; a bare
                # ``outcome=succeeded``/free-form note cannot mint a receipt.
                if not _has_provider_success_evidence(
                    provider_receipt_ref=provider_receipt_ref_value,
                    remote_resource_id=remote_resource_id_value,
                    remote_status=remote_status_value,
                    provider_observed_at=provider_observed_at_value,
                    evidence_artifact_ids=evidence_ids,
                    evidence_note=evidence_note_value,
                ):
                    raise OperationsInvalidTransitionError(
                        "provider reconciliation requires a receipt or bounded remote postcondition"
                    )
                if confirmation_level_value != "reconciled":
                    raise OperationsInvalidTransitionError(
                        "human provider reconciliation must use reconciled confirmation"
                    )
        negative_evidence = None
        if normalized == "failed" and publication_budget is not None:
            negative_evidence = await self._media_not_submitted_evidence(
                session, actor, action, provider_receipt_ref=provider_receipt_ref,
                remote_resource_id=remote_resource_id, remote_status=remote_status,
                provider_observed_at=provider_observed_at, evidence_note=evidence_note_value)
            if publication_budget[2] is not None and (
                str(outcome or "").strip().lower() != "not_submitted" or negative_evidence is None
            ):
                raise OperationsInvalidTransitionError("publication failure reconciliation requires confirmed not_submitted lookup evidence")
        unresolved.status = normalized
        if evidence_ids:
            unresolved.evidence_artifact_ids = [str(item) for item in evidence_ids]
        if result_summary_value:
            unresolved.result_summary = result_summary_value
        if evidence_note_value:
            unresolved.evidence_note = evidence_note_value
        if reason_value:
            unresolved.error_message = reason_value
        unresolved.finished_at = unresolved.finished_at or datetime.utcnow()
        action.status = normalized
        action.version = int(action.version or 1) + 1
        receipt = None
        if normalized == "succeeded":
            receipt = ExternalActionReceipt(
                action_id=action.id,
                attempt_id=unresolved.id,
                owner_user_id=action.owner_user_id,
                action_version=int(action.action_version or 1),
                provider_receipt_ref=provider_receipt_ref_value,
                remote_resource_id=remote_resource_id_value,
                remote_url=remote_url_value,
                remote_status=remote_status_value,
                provider_observed_at=provider_observed_at_value,
                evidence_note=evidence_note_value,
                confirmation_level=confirmation_level_value,
                evidence_artifact_ids=[str(item) for item in evidence_ids],
            )
            session.add(receipt)
        await self._flush_only(session)
        await self._event(
            session,
            actor=actor,
            entity_type="action",
            entity_id=action.id,
            event_type=f"action.reconciled.{normalized}",
            owner_user_id=action.owner_user_id,
            project_id=action.project_id,
            payload={
                "attempt_id": str(unresolved.id),
                "outcome": normalized,
                "evidence_artifact_ids": [str(item) for item in evidence_ids],
                "version": action.version,
                "receipt_id": str(receipt.id) if receipt is not None else None,
            },
        )
        if receipt is not None:
            await self._event(
                session,
                actor=actor,
                entity_type="action",
                entity_id=action.id,
                event_type="action.receipt.created",
                owner_user_id=action.owner_user_id,
                project_id=action.project_id,
                payload={
                    "attempt_id": str(unresolved.id),
                    "receipt_id": str(receipt.id),
                    "action_version": action.action_version,
                    "confirmation_level": receipt.confirmation_level,
                    "reconciled": True,
                },
            )
        if negative_evidence is not None:
            await self._record_media_not_submitted(session, actor, action, unresolved, negative_evidence)
        await self._flush_commit(session)
        return await self.get_action(session, actor, action.id)

    reconcile = reconcile_action

    async def list_events(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        entity_type: str,
        entity_id: UUID | str,
        limit: int = _ACTION_TIMELINE_LIMIT,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        session = self._resolve_session(session)
        if actor is None:
            raise OperationsValidationError("actor is required")
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= _ACTION_TIMELINE_LIMIT
        ):
            raise OperationsValidationError("limit must be between 1 and 200")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise OperationsValidationError("offset must be a non-negative integer")
        parsed = _as_uuid(entity_id, "entity_id")
        assert parsed is not None
        rows = await self._scalars(
            session,
            select(OperationEvent)
            .where(OperationEvent.entity_type == str(entity_type), OperationEvent.entity_id == parsed)
            .order_by(OperationEvent.created_at.desc(), OperationEvent.id.desc())
            .offset(offset)
            .limit(limit),
        )
        result: list[dict[str, Any]] = []
        # Fetch the newest page while rendering each page chronologically.
        for row in reversed(rows):
            await self._assert_entity_access(session, actor, row, permission="read")
            result.append(row.to_safe_dict())
        return result


def create_operations_service(
    session: Any | None = None,
    *,
    provider_adapter: Any | None = None,
) -> OperationsService:
    """Build the production service with reviewed provider adapters enabled.

    Bare ``OperationsService()`` remains fail-closed for unit tests and callers
    that intentionally need a provider-neutral/manual kernel.  Production
    composition roots use this factory so X/YouTube provider execution is
    available only through the audited ExternalAction boundary.
    """

    if provider_adapter is None:
        provider_adapter = feature_modules.external_action_provider_adapter()
    return OperationsService(session=session, provider_adapter=provider_adapter)


__all__ = [
    "OperationsService",
    "create_operations_service",
    "OperationsError",
    "OperationsNotFoundError",
    "OperationsAuthorizationError",
    "OperationsConflictError",
    "OperationsStaleVersionError",
    "OperationsValidationError",
    "OperationsInvalidTransitionError",
    "OperationsHumanRequiredError",
    "canonical_json",
    "canonicalize_payload",
    "default_opportunity_title",
    "safe_opportunity_title",
    "sha256_bytes",
    "sha256_text",
    "sha256_json",
    "payload_hash",
]
