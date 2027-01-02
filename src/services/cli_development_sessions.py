"""Durable sessions for trusted, Windows-installed development CLIs.

The HTTP/API layer is intentionally kept outside this module.  This service
owns session admission and projects its turns from work chats.  It does
not start a provider process or create a private queue.

The trusted Windows lane is an explicit deployment policy.  It is disabled by
default because it is a Windows-user authority boundary, rather than an OS
sandbox.  Every request still rechecks the policy, the immutable Agent
binding, and the effective Agent capabilities before it is admitted.
"""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import os
import stat
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError

from ..memory.models import (
    AgentExecutionBinding,
    ConversationParticipant,
    ConversationSession,
)
from .agent_authority import AgentAuthorityResolver
from .agent_model_routing import AgentModelRouteError, assert_registered_route_backend
from .agent_role_context import AgentRoleContext, build_agent_role_context
from .conversation_agent_service import (
    AgentExecutionBindingSnapshot,
    ConversationAgentConflictError,
    ConversationAgentService,
    ConversationAgentValidationError,
)
# edition:personal begin personal-ai
from .muse_remote_execution import (
    MUSE_EXECUTION_TARGET,
    MUSE_PROVIDER,
    REMOTE_AGENT_DELEGATE,
)
# edition:personal end personal-ai


CLI_DEVELOPMENT_CONTEXT_KEY = "cli_development"
CLI_DEVELOPMENT_SCHEMA_VERSION = 1
CLI_DEVELOPMENT_CAPABILITIES = (
    "command_execute",
    "workspace_read",
    "workspace_write",
)
CLI_DEVELOPMENT_PERMISSION_MODES = frozenset({"native_default", "standard", "accept_edits"})
CLI_ROLE_CONTEXT_MODES = frozenset({"raw", "agent_role"})
CLI_PROVIDER_PERMISSION_MODES = {
    "antigravity-cli": frozenset({"native_default", "standard", "accept_edits"}),
    "claude-cli": frozenset({"native_default", "standard", "accept_edits"}),
    "codex-cli": frozenset({"native_default", "standard"}),
    "grok-cli": frozenset({"native_default", "standard"}),
}
# 会話を遠隔の実行先で進める提供元。追加の遠隔実行先がない版では無い。
REMOTE_PROVIDER: str | None = None
REMOTE_EXECUTION_TARGET: str | None = None
REMOTE_SESSION_CAPABILITIES: tuple[str, ...] = ()
# edition:personal begin personal-ai
REMOTE_PROVIDER = MUSE_PROVIDER
REMOTE_EXECUTION_TARGET = MUSE_EXECUTION_TARGET
REMOTE_SESSION_CAPABILITIES = (REMOTE_AGENT_DELEGATE,)
# edition:personal end personal-ai


class CLIDevelopmentSessionError(RuntimeError):
    """A stable, API-safe error raised by this service."""

    status_code = 400
    code = "cli_development_session_error"

    def __init__(self, message: str | None = None, *, code: str | None = None) -> None:
        self.code = str(code or self.code)
        super().__init__(message or self.code)


class CLIDevelopmentSessionNotFound(CLIDevelopmentSessionError):
    status_code = 404
    code = "cli_development_session_not_found"


class CLIDevelopmentSessionForbidden(CLIDevelopmentSessionError):
    status_code = 403
    code = "cli_development_session_forbidden"


class CLIDevelopmentSessionConflict(CLIDevelopmentSessionError):
    status_code = 409
    code = "cli_development_session_conflict"


class CLIDevelopmentSessionInvalid(CLIDevelopmentSessionError):
    status_code = 400
    code = "cli_development_session_invalid"


class CLIDevelopmentSessionUnavailable(CLIDevelopmentSessionError):
    status_code = 409
    code = "cli_development_session_unavailable"


class CLIDevelopmentSessionStorageError(CLIDevelopmentSessionError):
    status_code = 503
    code = "cli_development_session_storage_error"


def _is_unique_integrity_error(exc: BaseException) -> bool:
    original = getattr(exc, "orig", None)
    state = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    if str(state or "") == "23505":
        return True
    detail = str(original or exc).casefold()
    return "unique constraint failed" in detail or "duplicate key value" in detail


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    """Read a bounded config value without invoking arbitrary object methods."""

    if isinstance(config, Mapping):
        return config.get(key, default)
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except TypeError:
            try:
                return getter(key)
            except Exception:
                return default
    return getattr(config, key, default)


def _section(config: Any) -> Mapping[str, Any]:
    raw = _config_get(config, "cli_development_sessions", {})
    return _as_mapping(raw)


def _text(value: Any, *, field_name: str, limit: int = 512, required: bool = True) -> str:
    if value is None:
        text = ""
    else:
        text = str(value)
    if required and not text:
        raise CLIDevelopmentSessionInvalid(
            f"{field_name} is required", code=f"{field_name}_required"
        )
    if len(text) > limit:
        raise CLIDevelopmentSessionInvalid(
            f"{field_name} is too long", code=f"{field_name}_too_long"
        )
    return text


def _identifier(value: Any, *, field_name: str, limit: int = 255) -> str:
    # Identifiers may be normalized for matching.  Prompt/content values never
    # pass through this helper, so their leading/trailing whitespace survives.
    text = _text(value, field_name=field_name, limit=limit)
    normalized = text.strip()
    if not normalized:
        raise CLIDevelopmentSessionInvalid(
            f"{field_name} is required", code=f"{field_name}_required"
        )
    return normalized


def normalize_cli_capabilities(value: Any) -> tuple[str, ...]:
    """Return the canonical capability ceiling.

    ``None`` means the legacy full ceiling.  An explicit empty or unknown
    value is rejected so it can never widen back to the default.
    """

    if value is None:
        return CLI_DEVELOPMENT_CAPABILITIES
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise CLIDevelopmentSessionInvalid("allowed_capabilities must be a list", code="allowed_capabilities_invalid")
    items = [item.strip() if isinstance(item, str) else "" for item in value]
    if not items or any(not item or item not in CLI_DEVELOPMENT_CAPABILITIES for item in items):
        raise CLIDevelopmentSessionInvalid("allowed_capabilities must be a non-empty subset of the known capabilities", code="allowed_capabilities_invalid")
    return tuple(sorted(set(items)))


def pinned_cli_capabilities(context: Mapping[str, Any]) -> tuple[str, ...]:
    """Read the ceiling pinned at create time; malformed state fails closed."""

    # Only a genuinely absent field is a legacy session; a present null or
    # malformed value is corrupted state and must not widen to the default.
    if "allowed_capabilities" not in context:
        return CLI_DEVELOPMENT_CAPABILITIES
    try:
        if context["allowed_capabilities"] is None:
            raise CLIDevelopmentSessionInvalid("allowed_capabilities is null", code="allowed_capabilities_invalid")
        return normalize_cli_capabilities(context["allowed_capabilities"])
    except CLIDevelopmentSessionInvalid as exc:
        raise CLIDevelopmentSessionUnavailable("pinned session capabilities are invalid", code="session_capabilities_invalid") from exc


def pinned_cli_role_context(context: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return metadata for an explicitly managed Agent role context.

    Raw and legacy sessions have no role-context fields.  The role text is
    deliberately rebuilt from the immutable binding at dispatch time and is
    never persisted in session, manifest, Work, Run, or event projections.
    """

    mode = context.get("role_context_mode")
    if mode in (None, ""):
        return None
    if mode != "agent_role":
        raise CLIDevelopmentSessionUnavailable(
            "pinned role context mode is invalid", code="role_context_invalid"
        )
    try:
        schema_version = int(context.get("role_context_schema_version") or 0)
    except (TypeError, ValueError):
        schema_version = 0
    pins: dict[str, Any] = {
        "mode": "agent_role",
        "context_schema_version": schema_version,
        "agent_id": str(context.get("role_context_agent_id") or ""),
        "agent_revision_id": str(context.get("role_context_agent_revision_id") or ""),
        "role_context_sha256": str(context.get("role_context_sha256") or ""),
    }
    if (
        schema_version != 1
        or not pins["agent_id"]
        or not pins["agent_revision_id"]
        or len(pins["role_context_sha256"]) != 64
    ):
        raise CLIDevelopmentSessionUnavailable(
            "pinned role context is incomplete", code="role_context_invalid"
        )
    return pins


def _build_pinned_role_context(
    binding: Any, context: Mapping[str, Any] | None = None
) -> AgentRoleContext:
    """Build role text and, when supplied, verify every persisted pin."""

    try:
        role_context = build_agent_role_context(binding)
    except (TypeError, ValueError, AttributeError) as exc:
        raise CLIDevelopmentSessionConflict(
            "Agent role context is unavailable", code="agent_role_context_unavailable"
        ) from exc
    if context is not None:
        pins = pinned_cli_role_context(context)
        expected = {
            "mode": role_context.mode,
            "context_schema_version": role_context.context_schema_version,
            "agent_id": role_context.agent_id,
            "agent_revision_id": role_context.agent_revision_id,
            "role_context_sha256": role_context.role_context_sha256,
        }
        if pins != expected:
            raise CLIDevelopmentSessionConflict(
                "Agent role context differs from the fixed session context",
                code="agent_role_context_mismatch",
            )
    return role_context


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _json_hash(value: Any) -> str:
    return _sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str))


def _utcnow() -> datetime:
    return datetime.utcnow()


def _safe_uuid(value: Any) -> str | None:
    if value in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


@dataclass(frozen=True)
class CLIDevelopmentPolicy:
    """Effective trusted-Windows policy with a safe diagnostic projection."""

    enabled: bool = False
    execution_lane: str = "disabled"
    allowed_roots: tuple[str, ...] = ()
    allowed_owner_ids: tuple[str, ...] = ()
    allowed_agent_ids: tuple[str, ...] = ()
    allowed_permission_modes: tuple[str, ...] = tuple(sorted(CLI_DEVELOPMENT_PERMISSION_MODES))
    provider_cache_roots: Mapping[str, str] = field(default_factory=dict)
    source: str = "default"
    platform: str = "windows"

    def default_permission_mode(self, provider: str | None = None) -> str | None:
        """Pick a non-elevating default supported by policy and providers.

        ``accept_edits`` remains available only as an explicit request.  The
        status projection has no provider selection, so it uses the modes
        supported by every registered CLI provider.
        """

        if provider is None:
            supported = set(CLI_DEVELOPMENT_PERMISSION_MODES)
            for provider_modes in CLI_PROVIDER_PERMISSION_MODES.values():
                supported.intersection_update(provider_modes)
        else:
            supported = set(
                CLI_PROVIDER_PERMISSION_MODES.get(
                    str(provider).strip().lower(), frozenset()
                )
            )
        allowed = set(self.allowed_permission_modes).intersection(supported)
        return next(
            (mode for mode in ("native_default", "standard") if mode in allowed),
            None,
        )

    def to_diagnostic(self, *, cwd: str | None = None, owner_id: str | None = None) -> dict[str, Any]:
        effective = {
            "enabled": bool(self.enabled),
            "execution_lane": self.execution_lane,
            "allowed_roots": list(self.allowed_roots),
            "allowed_owner_ids": list(self.allowed_owner_ids),
            "allowed_agent_ids": list(self.allowed_agent_ids),
            "default_permission_mode": self.default_permission_mode(),
            "allowed_permission_modes": list(self.allowed_permission_modes),
            "provider_cache_roots": dict(self.provider_cache_roots),
        }
        return {
            "source": self.source,
            "effective": effective,
            "policy": {
                "platform": self.platform,
                "cwd": cwd,
                "owner_id": owner_id,
                "windows_user_authority": self.execution_lane == "trusted_windows",
                "sandbox": False,
            },
        }


def cli_development_policy(config: Any | None = None) -> CLIDevelopmentPolicy:
    """Resolve policy without enabling the lane implicitly."""

    section = _section(config)
    trusted = _as_mapping(section.get("trusted_windows", {}))
    raw = trusted
    configured_enabled = section.get("enabled") is True and trusted.get("enabled") is True
    source = "config" if section else "default"
    roots: list[str] = []
    for item in raw.get("allowed_roots", ()) or ():
        if item not in (None, ""):
            roots.append(str(item))
    owners = tuple(dict.fromkeys(str(item).strip() for item in (raw.get("allowed_owner_ids", ()) or ()) if str(item).strip()))
    agents = tuple(dict.fromkeys(str(item).strip() for item in (raw.get("allowed_agent_ids", ()) or ()) if str(item).strip()))
    raw_cache_roots = raw.get("provider_cache_roots", {})
    cache_roots = {
        str(provider).strip().lower(): str(path)
        for provider, path in raw_cache_roots.items()
        if str(provider).strip() and path not in (None, "")
    } if isinstance(raw_cache_roots, Mapping) else {}
    lane = str(raw.get("execution_lane") or "disabled").strip().lower()
    allowed_modes: tuple[str, ...]
    if "allowed_permission_modes" not in raw:
        allowed_modes = ("native_default",)
    else:
        raw_allowed_modes = raw.get("allowed_permission_modes")
        if not isinstance(raw_allowed_modes, (list, tuple, set, frozenset)):
            allowed_modes = ()
        else:
            normalized_modes = tuple(
                str(item).strip().lower() if isinstance(item, str) else ""
                for item in raw_allowed_modes
            )
            allowed_modes = (
                tuple(dict.fromkeys(normalized_modes))
                if normalized_modes
                and all(item in CLI_DEVELOPMENT_PERMISSION_MODES for item in normalized_modes)
                else ()
            )
    platform_name = str(raw.get("platform") or "windows").strip().lower()
    return CLIDevelopmentPolicy(
        enabled=configured_enabled if section else False,
        execution_lane=lane,
        allowed_roots=tuple(roots),
        allowed_owner_ids=owners,
        allowed_agent_ids=agents,
        allowed_permission_modes=allowed_modes,
        provider_cache_roots=cache_roots,
        source=source,
        platform=platform_name,
    )


def _has_reparse_attribute(path: Path) -> bool:
    try:
        info = path.lstat()
        attributes = int(getattr(info, "st_file_attributes", 0) or 0)
        return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except (OSError, ValueError):
        return True


def canonical_windows_cwd(value: Any, roots: Sequence[str]) -> str:
    """Canonicalize a cwd and reject reparse paths outside trusted roots."""

    raw = _text(value, field_name="working_directory", limit=1024)
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise CLIDevelopmentSessionInvalid("working_directory must be absolute", code="working_directory_absolute_required")
    try:
        raw_current = Path(candidate.anchor or candidate.root)
        for part in candidate.parts[1:] if candidate.anchor else candidate.parts:
            raw_current = raw_current / part
            if _has_reparse_attribute(raw_current):
                raise CLIDevelopmentSessionForbidden("reparse paths are not trusted", code="working_directory_reparse_denied")
        resolved = Path(os.path.realpath(str(candidate)))
    except (OSError, ValueError) as exc:
        raise CLIDevelopmentSessionInvalid("working_directory cannot be resolved", code="working_directory_invalid") from exc
    if not resolved.exists() or not resolved.is_dir():
        raise CLIDevelopmentSessionInvalid("working_directory is unavailable", code="working_directory_unavailable")
    # Check each existing component.  A symlink/reparse component may point
    # back into an allowed root today and still be swapped before launch.
    current = Path(resolved.anchor or resolved.root)
    for part in resolved.parts[1:] if resolved.anchor else resolved.parts:
        current = current / part
        if _has_reparse_attribute(current):
            raise CLIDevelopmentSessionForbidden("reparse paths are not trusted", code="working_directory_reparse_denied")
    canonical_roots: list[Path] = []
    for raw_root in roots:
        raw_root_path = Path(str(raw_root))
        if not raw_root_path.is_absolute() or _has_reparse_attribute(raw_root_path):
            continue
        root = Path(os.path.realpath(str(raw_root_path)))
        if not root.exists() or not root.is_dir() or _has_reparse_attribute(root):
            continue
        canonical_roots.append(root)
    if not canonical_roots:
        raise CLIDevelopmentSessionForbidden("trusted Windows roots are unavailable", code="trusted_windows_roots_unavailable")
    for root in canonical_roots:
        try:
            resolved.relative_to(root)
            return str(resolved)
        except ValueError:
            continue
    raise CLIDevelopmentSessionForbidden("working_directory is outside trusted roots", code="working_directory_outside_allowed_root")


_CLI_BACKEND_ALIASES = frozenset({"cli", "native", "command_line"})


def _executable_routes(binding: Any) -> list[Mapping[str, Any]]:
    raw = getattr(binding, "route_snapshot", None)
    if raw is None and isinstance(binding, Mapping):
        raw = binding.get("route_snapshot")
    if not isinstance(raw, Mapping):
        return []
    roles = raw.get("roles", raw)
    if not isinstance(roles, Mapping):
        return []
    routes: list[Mapping[str, Any]] = []
    for route in roles.values():
        if not isinstance(route, Mapping) or route.get("error"):
            continue
        provider = str(route.get("provider") or "").strip().lower()
        if provider == REMOTE_PROVIDER:
            if str(route.get("backend") or "").strip().lower() != "remote":
                continue
            if route.get("model") not in (None, "") or route.get("effort") not in (None, ""):
                continue
        elif not provider or not str(route.get("model") or "").strip():
            continue
        routes.append(route)
    return routes


def _binding_value(binding: Any, name: str, default: Any = None) -> Any:
    if isinstance(binding, Mapping):
        return binding.get(name, default)
    return getattr(binding, name, default)


# edition:personal begin personal-ai
def _muse_chat_route(binding: Any) -> Mapping[str, Any]:
    """Return the bound AgentRevision Chat route for Muse admission.

    New v2 snapshots may expose ``chat`` directly. Older immutable snapshots
    use the ``operator`` role, whose v2 mapping is the Chat model role; keep
    that historical spelling readable while requiring the route itself to be
    the typed Muse remote route.
    """

    raw = _binding_value(binding, "route_snapshot")
    roles = raw.get("roles", raw) if isinstance(raw, Mapping) else {}
    route = roles.get("chat") if isinstance(roles, Mapping) else None
    if not isinstance(route, Mapping):
        route = roles.get("operator") if isinstance(roles, Mapping) else None
    if (
        not isinstance(route, Mapping)
        or str(route.get("provider") or "").strip().casefold() != MUSE_PROVIDER
        or str(route.get("backend") or "").strip().casefold() != "remote"
        or route.get("model") not in (
            None,
            "",
            "muse-chat",
        )
        or route.get("effort") not in (None, "")
    ):
        raise CLIDevelopmentSessionConflict(
            "AgentRevision Chat route is not a Muse remote route",
            code="agent_route_mismatch",
        )
    return {
        "provider": MUSE_PROVIDER,
        "model": None,
        "effort": None,
        "backend": "remote",
        "route_source": str(route.get("route_source") or "")[:80],
    }
# edition:personal end personal-ai


def _assert_route(binding: Any, *, provider: str, model: str | None, effort: str | None) -> dict[str, Any]:
    routes = [
        # edition:personal begin personal-ai
        _muse_chat_route(binding),
        # edition:personal end personal-ai
    ] if provider.strip().casefold() == REMOTE_PROVIDER else _executable_routes(binding)
    if not routes:
        raise CLIDevelopmentSessionConflict("Agent route is unavailable", code="agent_route_unavailable")
    want = (provider.strip().lower(), str(model or "").strip(), str(effort or "").strip())
    matches: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    declared_backends: dict[tuple[str, str, str, str], str] = {}
    for route in routes:
        route_provider = str(route.get("provider") or "").strip().lower()
        actual = (
            route_provider,
            str(route.get("model") or "").strip(),
            str(route.get("effort") or route.get("reasoning_effort") or "").strip(),
        )
        if actual != want:
            continue
        backend = str(route.get("backend") or "").strip().lower()
        kind = "remote" if route_provider == REMOTE_PROVIDER else "cli" if not backend or backend in _CLI_BACKEND_ALIASES else backend
        # edition:personal begin personal-ai
        if route_provider == MUSE_PROVIDER and backend != "remote":
            continue
        # edition:personal end personal-ai
        declared_backends.setdefault((*actual, kind), backend)
        matches.setdefault(
            (*actual, kind),
            {
                "provider": actual[0],
                "model": None if route_provider == REMOTE_PROVIDER else actual[1],
                "effort": None if route_provider == REMOTE_PROVIDER else actual[2],
                "backend": "remote" if route_provider == REMOTE_PROVIDER else backend or "cli",
                "route_source": str(route.get("route_source") or "")[:80],
            },
        )
    if not matches:
        raise CLIDevelopmentSessionConflict(
            "Agent route does not match the fixed CLI session route",
            code="agent_route_mismatch",
        )
    if len(matches) > 1:
        raise CLIDevelopmentSessionConflict("Agent route is ambiguous", code="agent_route_ambiguous")
    (key, result), = matches.items()
    if key[3] == "remote":
        return result
    if key[3] != "cli":
        raise CLIDevelopmentSessionConflict("Agent route is not a CLI route", code="agent_route_backend_mismatch")
    try:
        assert_registered_route_backend(key[0], "cli", ingress="cli")
    except AgentModelRouteError as exc:
        code = "cli_route_not_supported" if exc.code == "agent_route_provider_unsupported" else exc.code
        raise CLIDevelopmentSessionConflict("Agent route is not supported by the CLI", code=code) from exc
    return result


def _decision_allowed(decision: Any) -> bool:
    if isinstance(decision, Mapping):
        return bool(decision.get("allowed", False))
    return bool(getattr(decision, "allowed", False))


@dataclass(frozen=True)
class CreateCLIDevelopmentSessionRequest:
    owner_id: str
    agent_id: str
    agent_revision_id: str | None
    provider: str
    model: str | None
    effort: str
    working_directory: str | None
    idempotency_key: str
    actor_role: str | None = None
    title: str = ""
    project_id: str | None = None
    permission_mode: str | None = None
    allowed_capabilities: tuple[str, ...] = CLI_DEVELOPMENT_CAPABILITIES
    role_context_mode: str = "raw"
    execution_target: str | None = None
    provided_fields: frozenset[str] = frozenset()

    @classmethod
    def from_value(cls, value: Any = None, **kwargs: Any) -> "CreateCLIDevelopmentSessionRequest":
        source = dict(value) if isinstance(value, Mapping) else {}
        source.update(kwargs)
        provided_raw = source.get("_provided_fields")
        provided = (
            frozenset(str(item) for item in provided_raw)
            if isinstance(provided_raw, (list, tuple, set, frozenset))
            else frozenset(str(key) for key in source)
        )
        provider = _identifier(source.get("provider"), field_name="provider", limit=80).lower()
        remote = provider == REMOTE_PROVIDER
        if remote and provided.intersection(
            {"model", "permission_mode", "allowed_capabilities", "effort"}
        ):
            raise CLIDevelopmentSessionInvalid(
                f"{provider} does not accept local execution fields",
                code="remote_request_field_forbidden",
            )
        execution_target = source.get("execution_target")
        if remote and execution_target not in (None, REMOTE_EXECUTION_TARGET):
            raise CLIDevelopmentSessionInvalid(
                "execution_target does not match the server remote target",
                code="remote_execution_target_mismatch",
            )
        caps = REMOTE_SESSION_CAPABILITIES if remote else normalize_cli_capabilities(source.get("allowed_capabilities"))
        raw_role_context_mode = source.get("role_context_mode")
        role_context_mode = (
            "raw"
            if raw_role_context_mode is None
            else str(raw_role_context_mode).strip().lower()
        )
        if role_context_mode not in CLI_ROLE_CONTEXT_MODES:
            raise CLIDevelopmentSessionInvalid(
                "role_context_mode must be raw or agent_role",
                code="role_context_mode_invalid",
            )
        requested_revision = source.get("agent_revision_id")
        agent_revision_id = (
            None if requested_revision is None else _safe_uuid(requested_revision)
        )
        if requested_revision is not None and agent_revision_id is None:
            raise CLIDevelopmentSessionInvalid(
                "agent_revision_id is invalid", code="agent_revision_id_invalid"
            )
        return cls(
            owner_id=_identifier(source.get("owner_id", source.get("user_id")), field_name="owner_id"),
            agent_id=_identifier(source.get("agent_id"), field_name="agent_id"),
            agent_revision_id=agent_revision_id,
            provider=provider,
            model=(None if remote else _identifier(source.get("model"), field_name="model", limit=160)),
            effort=str(source.get("effort") or "").strip(),
            working_directory=(None if remote and source.get("working_directory") is None else
                               _text(source.get("working_directory"), field_name="working_directory", limit=1024)),
            idempotency_key=_text(source.get("idempotency_key"), field_name="idempotency_key", limit=512),
            actor_role=str(source.get("actor_role") or source.get("role") or "") or None,
            title=str(source.get("title") or "")[:200],
            project_id=str(source.get("project_id")) if source.get("project_id") not in (None, "") else None,
            permission_mode=(
                None
                if source.get("permission_mode") is None
                else str(source["permission_mode"]).strip().lower()
            ),
            allowed_capabilities=caps,
            role_context_mode=role_context_mode,
            execution_target=REMOTE_EXECUTION_TARGET if remote else execution_target,
            provided_fields=provided,
        )


@dataclass(frozen=True)
class SendCLIDevelopmentSessionRequest:
    owner_id: str
    content: str
    send_key: str

    @classmethod
    def from_value(cls, value: Any = None, **kwargs: Any) -> "SendCLIDevelopmentSessionRequest":
        source = dict(value) if isinstance(value, Mapping) else {}
        source.update(kwargs)
        return cls(
            owner_id=_identifier(source.get("owner_id", source.get("user_id")), field_name="owner_id"),
            content=_text(source.get("content"), field_name="content", limit=128_000),
            send_key=_text(source.get("send_key"), field_name="send_key", limit=512),
        )


def _board() -> Any:
    """Use the same chat execution service as the owner's other work."""
    # edition:personal begin free-team
    from .aoidots_kanban import get_kanban

    return get_kanban()
    # edition:personal end free-team
    raise CLIDevelopmentSessionUnavailable("this edition runs no CLI session turns", code="kanban_unavailable")


def _with_latest_turn(projection: dict[str, Any], card: Any) -> dict[str, Any]:
    if card is not None:
        from .cli_session_cards import session_status

        projection.update(card_id=str(card.id), run_id=card.run_id, status=session_status(card.status))
        # edition:personal begin free-team
        from .aoidots_kanban import view
        projection["card"] = view(card)
        # edition:personal end free-team
    return projection


class CLIDevelopmentSessionService:
    """Admission and projection facade for the CLI development lane."""

    def __init__(
        self,
        db_manager: Any | None = None,
        *,
        config: Any | None = None,
        agent_service: Any | None = None,
        authority_resolver: Any | None = None,
        clock: Any | None = None,
        remote_config_supplier: Any | None = None,
    ) -> None:
        self._remote_config_supplier = remote_config_supplier
        self._db_manager = db_manager
        self.config = config
        self.agent_service = agent_service or ConversationAgentService(db_manager, config=config)
        self.authority_resolver = authority_resolver or AgentAuthorityResolver(db_manager, config=config)
        self._clock = clock or _utcnow

    async def _session(self) -> Any:
        manager = self._db_manager
        if manager is None:
            from ..memory.database import get_database_manager

            manager = get_database_manager()
        value = manager.get_session()
        return await value if inspect.isawaitable(value) else value

    async def _close(self, session: Any) -> None:
        close = getattr(session, "close", None)
        if callable(close):
            value = close()
            if inspect.isawaitable(value):
                await value


    async def _rollback_async(self, session: Any) -> None:
        rollback = getattr(session, "rollback", None)
        if callable(rollback):
            value = rollback()
            if inspect.isawaitable(value):
                await value

    def policy_diagnostic(self, *, owner_id: str | None = None, working_directory: str | None = None) -> dict[str, Any]:
        policy = cli_development_policy(self.config)
        return policy.to_diagnostic(cwd=working_directory, owner_id=owner_id)

    # edition:personal begin personal-ai
    def _remote_target_config(self, *, _remote_config_snapshot: Any = None) -> Mapping[str, Any]:
        # Only trusted internal callers may supply a server-owned snapshot.
        config = self.config if _remote_config_snapshot is None else _remote_config_snapshot
        if isinstance(config, Mapping):
            section = config.get("remote_targets", {})
            return section.get("muse", {}) if isinstance(section, Mapping) and isinstance(section.get("muse", {}), Mapping) else {}
        getter = getattr(config, "get", None)
        if callable(getter):
            try:
                section = getter("remote_targets", {})
            except Exception:
                section = {}
            return section.get("muse", {}) if isinstance(section, Mapping) and isinstance(section.get("muse", {}), Mapping) else {}
        return {}

    async def _resolve_remote_config_snapshot(self, explicit: Any = None) -> Any:
        """Resolve a trusted server snapshot once at an operation boundary."""
        if explicit is not None:
            return explicit
        if self._remote_config_supplier is None:
            return None
        value = self._remote_config_supplier()
        if inspect.isawaitable(value):
            value = await value
        if value is None:
            raise CLIDevelopmentSessionUnavailable(
                "remote configuration is unavailable", code="remote_config_unavailable"
            )
        return value

    @staticmethod
    def _remote_allowlisted(value: str, raw: Any) -> bool:
        if isinstance(raw, str):
            values = [raw]
        elif isinstance(raw, (list, tuple, set, frozenset)):
            values = list(raw)
        else:
            values = []
        return bool(values) and value in {str(item).strip() for item in values if str(item).strip()}

    def _assert_remote_admission(
        self, *, owner_id: str, agent_id: str, _remote_config_snapshot: Any = None
    ) -> Mapping[str, Any]:
        target = self._remote_target_config(_remote_config_snapshot=_remote_config_snapshot)
        if not bool(target.get("enabled") is True or str(target.get("enabled") or "").strip().lower() in {"1", "true", "yes", "on"}):
            raise CLIDevelopmentSessionUnavailable("Muse remote target is disabled", code="remote_target_disabled")
        try:
            from ..features import Features

            if Features.is_enterprise() or not Features.is_enabled("remote_server_view"):
                raise CLIDevelopmentSessionForbidden("Muse remote target is unavailable for this feature profile", code="remote_target_feature_denied")
        except CLIDevelopmentSessionError:
            raise
        except Exception as exc:
            raise CLIDevelopmentSessionUnavailable("Muse remote feature gate is unavailable", code="remote_target_feature_unavailable") from exc
        if not self._remote_allowlisted(owner_id, target.get("allowed_owner_ids")):
            raise CLIDevelopmentSessionForbidden("owner is not allowed for the Muse remote target", code="remote_target_owner_denied")
        if not self._remote_allowlisted(agent_id, target.get("allowed_agent_ids")):
            raise CLIDevelopmentSessionForbidden("Agent is not allowed for the Muse remote target", code="remote_target_agent_denied")
        credential_ref = ""
        for key in ("owner_credential_refs", "credentials_by_owner", "credential_refs"):
            refs = target.get(key)
            if isinstance(refs, Mapping) and refs.get(owner_id) not in (None, ""):
                credential_ref = str(refs.get(owner_id)).strip()
                break
        if not credential_ref and target.get("credential_ref") not in (None, ""):
            credential_ref = str(target.get("credential_ref")).strip()
        if not credential_ref:
            raise CLIDevelopmentSessionUnavailable("Muse owner credential reference is unavailable", code="remote_credential_ref_missing")
        if not bool(target.get("egress_enabled") is True or str(target.get("egress_enabled") or "").strip().lower() in {"1", "true", "yes", "on"}):
            raise CLIDevelopmentSessionUnavailable("Muse remote egress is disabled", code="remote_egress_disabled")
        return target
    # edition:personal end personal-ai

    def _policy_for_request(self, *, owner_id: str, agent_id: str, working_directory: str | None) -> tuple[CLIDevelopmentPolicy, str]:
        policy = cli_development_policy(self.config)
        if os.name != "nt" or policy.platform != "windows":
            raise CLIDevelopmentSessionUnavailable("trusted Windows lane is unavailable", code="trusted_windows_unavailable")
        if not policy.enabled or policy.execution_lane != "trusted_windows":
            raise CLIDevelopmentSessionUnavailable("trusted Windows lane is disabled", code="trusted_windows_disabled")
        if not policy.allowed_owner_ids:
            raise CLIDevelopmentSessionForbidden("trusted Windows owner allow-list is required", code="trusted_windows_owner_policy_missing")
        if owner_id not in policy.allowed_owner_ids:
            raise CLIDevelopmentSessionForbidden("owner is not allowed for the trusted Windows lane", code="trusted_windows_owner_denied")
        if policy.allowed_agent_ids and agent_id not in policy.allowed_agent_ids:
            raise CLIDevelopmentSessionForbidden("Agent is not allowed for the trusted Windows lane", code="trusted_windows_agent_denied")
        cwd = canonical_windows_cwd(working_directory, policy.allowed_roots)
        return policy, cwd

    @staticmethod
    def _validate_permission_mode(policy: CLIDevelopmentPolicy, requested: str) -> str:
        mode = str(requested or "").strip().lower()
        if mode not in CLI_DEVELOPMENT_PERMISSION_MODES:
            raise CLIDevelopmentSessionInvalid("unsupported permission mode", code="permission_mode_invalid")
        if mode not in policy.allowed_permission_modes:
            raise CLIDevelopmentSessionForbidden("permission mode is outside the deployment allow-list", code="permission_mode_denied")
        return mode

    @staticmethod
    def _validate_provider_permission_mode(provider: str, mode: str) -> None:
        supported = CLI_PROVIDER_PERMISSION_MODES.get(str(provider or "").strip().lower(), frozenset())
        if mode not in supported:
            raise CLIDevelopmentSessionInvalid(
                "provider does not support the requested permission mode",
                code="permission_mode_unsupported",
            )

    @classmethod
    def _resolve_permission_mode(
        cls,
        policy: CLIDevelopmentPolicy,
        provider: str,
        requested: str | None,
    ) -> str:
        if requested is None:
            mode = policy.default_permission_mode(provider)
            if mode is None:
                raise CLIDevelopmentSessionUnavailable(
                    "no safe default permission mode is available for this provider",
                    code="permission_mode_default_unavailable",
                )
        else:
            mode = cls._validate_permission_mode(policy, requested)
        cls._validate_provider_permission_mode(provider, mode)
        return mode

    @staticmethod
    def _provider_cache_root(policy: CLIDevelopmentPolicy, provider: str) -> str:
        raw = policy.provider_cache_roots.get(str(provider or "").strip().lower()) or policy.provider_cache_roots.get("*")
        if not raw:
            raise CLIDevelopmentSessionUnavailable("provider cache root is not explicitly configured", code="provider_cache_root_missing")
        lexical = Path(str(raw))
        if not lexical.is_absolute():
            raise CLIDevelopmentSessionForbidden("provider cache root is not trusted", code="provider_cache_root_invalid")
        current = Path(lexical.anchor or lexical.root)
        for part in lexical.parts[1:] if lexical.anchor else lexical.parts:
            current = current / part
            if _has_reparse_attribute(current):
                raise CLIDevelopmentSessionForbidden("provider cache root contains a reparse path", code="provider_cache_root_reparse_denied")
        path = Path(os.path.realpath(str(lexical)))
        if not path.exists() or not path.is_dir() or _has_reparse_attribute(path):
            raise CLIDevelopmentSessionForbidden("provider cache root is not trusted", code="provider_cache_root_invalid")
        return str(path)

    async def _resolve_authority(
        self,
        *,
        agent_id: str,
        revision_id: str,
        project_id: str | None,
        capabilities: Iterable[str],
        managed_backend: bool = False,
        actor_user_id: str | None = None,
        permission_controls_snapshot: bool = True,
    ) -> dict[str, Any]:
        decisions: dict[str, Any] = {}
        for capability in tuple(dict.fromkeys(str(item).strip() for item in capabilities if str(item).strip())):
            try:
                backend_options = (
                    {"_backend_execution_without_agent_tools": True}
                    if managed_backend else {}
                )
                decision = await self.authority_resolver.resolve(
                    agent_id=agent_id,
                    revision_id=revision_id,
                    project_id=project_id,
                    actor_user_id=actor_user_id,
                    permission_controls_snapshot=permission_controls_snapshot,
                    required_capability=capability,
                    tool_capabilities=tuple(capabilities),
                    harness_capabilities=tuple(capabilities),
                    **backend_options,
                )
            except Exception as exc:
                raise CLIDevelopmentSessionUnavailable("Agent authority is unavailable", code="agent_authority_unavailable") from exc
            decisions[capability] = decision.to_dict() if hasattr(decision, "to_dict") else dict(decision) if isinstance(decision, Mapping) else {"allowed": bool(getattr(decision, "allowed", False))}
            if not _decision_allowed(decision):
                reason = getattr(decision, "reason", None) or decisions[capability].get("reason") or "agent_authority_denied"
                raise CLIDevelopmentSessionForbidden("Agent authority denied", code=f"agent_authority_{str(reason)[:80]}")
        return decisions


    @staticmethod
    def _session_identity(owner_id: str, idempotency_key: str) -> uuid.UUID:
        return uuid.uuid5(uuid.NAMESPACE_URL, f"aoitalk:cli-development-session:v1:{owner_id}:{idempotency_key}")

    @staticmethod
    def _wire_create_fingerprint(
        request: CreateCLIDevelopmentSessionRequest,
        *,
        permission_mode_override: str | None = None,
        role_context_sha256: str | None = None,
        resolved_agent_revision_id: str | None = None,
    ) -> str:
        """Fingerprint only caller supplied create fields.

        Deployment-derived roots/policies are deliberately excluded so a
        lost response can reconcile the same idempotent request after a
        config reload; they remain pinned in the session context separately.
        """

        material = {
            "owner_id": request.owner_id,
            "agent_id": request.agent_id,
            "provider": request.provider,
            "model": request.model,
            "effort": request.effort,
            "working_directory": request.working_directory,
            "project_id": request.project_id,
            "permission_mode": (
                request.permission_mode
                if permission_mode_override is None
                else permission_mode_override
            ),
            "title": request.title,
            "allowed_capabilities": list(request.allowed_capabilities),
        }
        # edition:personal begin personal-ai
        if request.provider == MUSE_PROVIDER:
            material["execution_target"] = request.execution_target or MUSE_EXECUTION_TARGET
        # edition:personal end personal-ai
        if request.agent_revision_id is not None:
            # Exact-revision callers opt into a new identity component;
            # raw/legacy callers keep their historical request shape.
            material["agent_revision_id"] = request.agent_revision_id
        elif (
            request.role_context_mode == "agent_role"
            and resolved_agent_revision_id is not None
        ):
            # Keep caller omission distinct from an explicit wire pin while
            # binding managed admission to the revision resolved by authority.
            material["resolved_agent_revision_id"] = resolved_agent_revision_id
        if request.role_context_mode == "agent_role":
            material["role_context_mode"] = "agent_role"
            if role_context_sha256:
                material["role_context_sha256"] = role_context_sha256
        return _json_hash(material)

    @classmethod
    def _wire_create_fingerprint_matches(
        cls,
        request: CreateCLIDevelopmentSessionRequest,
        context: Mapping[str, Any],
        wire_fingerprint: str,
    ) -> bool:
        stored = context.get("wire_request_fingerprint")
        if stored == wire_fingerprint:
            return True
        # Before omitted mode was represented distinctly, an omitted value
        # was fingerprinted as native_default. Accept that receipt only when
        # the persisted mode confirms the same historical interpretation.
        if request.permission_mode is None and context.get("permission_mode") == "native_default":
            return stored == cls._wire_create_fingerprint(
                request, permission_mode_override="native_default"
            )
        return False

    @staticmethod
    def _context_tuple(
        *,
        owner_id: str,
        agent_id: str,
        provider: str,
        model: str | None,
        effort: str,
        working_directory: str | None,
        idempotency_key: str,
        project_id: str | None,
        permission_mode: str | None,
        title: str = "",
        allowed_capabilities: Sequence[str] = CLI_DEVELOPMENT_CAPABILITIES,
        execution_target: str | None = None,
    ) -> dict[str, Any]:
        context = {
            "schema_version": CLI_DEVELOPMENT_SCHEMA_VERSION,
            "owner_id": owner_id,
            "agent_id": agent_id,
            "provider": provider,
            "model": model,
            "effort": effort,
            "working_directory": working_directory,
            "idempotency_digest": _sha256(idempotency_key),
            "title": title,
            "allowed_capabilities": list(allowed_capabilities),
            "project_id": project_id,
            "permission_mode": permission_mode,
            "status": "queued",
            "admission_state": "creating",
            "native_state": "unknown",
        }
        if execution_target:
            context["execution_target"] = execution_target
        deployment_material = {
            "owner_id": owner_id,
            "agent_id": agent_id,
            "provider": provider,
            "model": model,
            "effort": effort,
            "working_directory": working_directory,
            "project_id": project_id,
            "permission_mode": permission_mode,
            "title": title,
            "allowed_capabilities": list(allowed_capabilities),
        }
        if execution_target:
            deployment_material["execution_target"] = execution_target
        context["deployment_fingerprint"] = _json_hash(deployment_material)
        return context

    @staticmethod
    def _context(row: Any) -> dict[str, Any]:
        context = getattr(row, "context", None)
        if not isinstance(context, Mapping):
            return {}
        raw = context.get(CLI_DEVELOPMENT_CONTEXT_KEY)
        return dict(raw) if isinstance(raw, Mapping) else {}

    @staticmethod
    def _is_remote_context(context: Mapping[str, Any]) -> bool:
        return str(context.get("provider") or "").strip().lower() == REMOTE_PROVIDER

    async def _binding_for_row(self, session: Any, row: Any) -> Any:
        context = self._context(row)
        binding_id = context.get("binding_id")
        revision_id = context.get("agent_revision_id")
        agent_id = context.get("agent_id") or getattr(row, "agent_id", None)
        if not binding_id or not agent_id or not revision_id:
            raise CLIDevelopmentSessionConflict("immutable Agent binding is missing", code="agent_binding_required")
        resolver = getattr(self.agent_service, "resolve_execution_binding_by_id", None)
        if callable(resolver):
            return await resolver(
                binding_id=binding_id,
                session_id=str(row.id),
                agent_id=agent_id,
                agent_revision_id=revision_id,
                db_session=session,
            )
        binding = await session.get(AgentExecutionBinding, uuid.UUID(str(binding_id)))
        if binding is None:
            raise CLIDevelopmentSessionConflict("immutable Agent binding is missing", code="agent_binding_required")
        return AgentExecutionBindingSnapshot.from_row(binding)

    # edition:personal begin personal-ai
    async def list_muse_agents(self, *, owner_id: str, actor_role: str) -> list[dict[str, str]] | None:
        """Preflight the same admission as create, without persisting a binding."""
        try:
            snapshot = await self._resolve_remote_config_snapshot()
        except Exception:
            return None
        target = self._remote_target_config(_remote_config_snapshot=snapshot)
        ids = target.get("allowed_agent_ids") or ()
        if isinstance(ids, str):
            ids = (ids,)
        if not isinstance(ids, (list, tuple, set, frozenset)):
            return []
        candidates = []
        for aid in dict.fromkeys(str(item).strip() for item in ids):
            try:
                req = CreateCLIDevelopmentSessionRequest.from_value({
                    "owner_id": owner_id, "actor_role": actor_role, "agent_id": aid,
                    "provider": MUSE_PROVIDER, "idempotency_key": "discover-muse",
                })
                binding, _, _, _, _ = await self._preflight_remote_session(
                    req, session_id=uuid.uuid4(), wire_fingerprint="", _remote_config_snapshot=snapshot,
                )
            except CLIDevelopmentSessionError:
                continue
            candidates.append({
                "agent_id": str(binding.agent_id),
                "agent_revision_id": str(binding.agent_revision_id),
                "display_name": binding.display_name,
            })
        return candidates

    async def _preflight_remote_session(
        self,
        req: CreateCLIDevelopmentSessionRequest,
        *,
        session_id: uuid.UUID,
        wire_fingerprint: str,
        _remote_config_snapshot: Any = None,
    ) -> tuple[AgentExecutionBindingSnapshot, dict[str, Any], Any, str, dict[str, Any]]:
        """Admit one typed Muse route without entering local CLI policy."""

        self._assert_remote_admission(owner_id=req.owner_id, agent_id=req.agent_id, _remote_config_snapshot=_remote_config_snapshot)
        try:
            agent, revision = await self.agent_service.validate_agent_selection(
                agent_id=req.agent_id,
                actor_user_id=req.owner_id,
                actor_role=req.actor_role,
                project_id=req.project_id,
            )
        except CLIDevelopmentSessionError:
            raise
        except Exception as exc:
            raise CLIDevelopmentSessionForbidden("Agent selection is not authorized", code="agent_selection_denied") from exc
        agent_id = str(getattr(agent, "id", None) or req.agent_id)
        revision_id = str(getattr(revision, "id", None) or "")
        if req.agent_revision_id is not None and revision_id != req.agent_revision_id:
            raise CLIDevelopmentSessionConflict(
                "Requested AgentRevision is stale", code="agent_revision_stale"
            )
        pin_turn_binding = getattr(self.agent_service, "pin_turn_binding", None)
        if not callable(pin_turn_binding):
            raise CLIDevelopmentSessionUnavailable(
                "Atomic remote AgentRevision admission is unavailable",
                code="agent_revision_pin_unavailable",
            )
        try:
            expected_snapshot = AgentExecutionBindingSnapshot.from_revision(
                session_id=session_id,
                agent=agent,
                revision=revision,
                config=self.config if _remote_config_snapshot is None else _remote_config_snapshot,
                created_by=req.owner_id,
            )
            route = _assert_route(expected_snapshot, provider=MUSE_PROVIDER, model=None, effort=None)
            role_context = (
                _build_pinned_role_context(expected_snapshot)
                if req.role_context_mode == "agent_role"
                else None
            )
            if role_context is not None:
                wire_fingerprint = self._wire_create_fingerprint(
                    req,
                    role_context_sha256=role_context.role_context_sha256,
                    resolved_agent_revision_id=revision_id,
                )
        except CLIDevelopmentSessionError:
            raise
        except ConversationAgentValidationError as exc:
            raise CLIDevelopmentSessionConflict("Agent route is unavailable", code="agent_route_unavailable") from exc
        except Exception as exc:
            raise CLIDevelopmentSessionConflict("Agent route is unavailable", code="agent_route_unavailable") from exc
        authority = await self._resolve_authority(
            agent_id=agent_id,
            revision_id=revision_id,
            project_id=req.project_id,
            capabilities=REMOTE_SESSION_CAPABILITIES,
            managed_backend=True,
            actor_user_id=req.owner_id,
            permission_controls_snapshot=True,
        )
        return expected_snapshot, route, role_context, wire_fingerprint, authority

    async def _create_remote_session(
        self,
        req: CreateCLIDevelopmentSessionRequest,
        *,
        session_id: uuid.UUID,
        wire_fingerprint: str,
        _remote_config_snapshot: Any = None,
    ) -> dict[str, Any]:
        """Admit one typed Muse route without entering local CLI policy."""

        expected_snapshot, route, role_context, wire_fingerprint, authority = await self._preflight_remote_session(
            req, session_id=session_id, wire_fingerprint=wire_fingerprint, _remote_config_snapshot=_remote_config_snapshot,
        )
        agent_id = str(expected_snapshot.agent_id)
        revision_id = str(expected_snapshot.agent_revision_id)
        pin_turn_binding = self.agent_service.pin_turn_binding
        context_tuple = self._context_tuple(
            owner_id=req.owner_id,
            agent_id=agent_id,
            provider=MUSE_PROVIDER,
            model=None,
            effort="",
            working_directory=req.working_directory,
            idempotency_key=req.idempotency_key,
            project_id=req.project_id,
            permission_mode=None,
            title=req.title,
            allowed_capabilities=REMOTE_SESSION_CAPABILITIES,
            execution_target=MUSE_EXECUTION_TARGET,
        )
        context_tuple["agent_revision_id"] = revision_id
        # Muse has no local native session handle.  The shared context tuple
        # keeps the legacy local default; remove it only for this remote lane.
        context_tuple.pop("native_state", None)
        context_tuple.update(
            {
                "wire_request_fingerprint": wire_fingerprint,
                "remote_target_key": str(session_id),
                "remote_binding_state": "unbound",
                "route": route,
                "authority": authority,
                "policy": {
                    "execution_target": MUSE_EXECUTION_TARGET,
                    "local_filesystem": False,
                    "sandbox": "remote_uncontrolled",
                },
            }
        )
        deployment_material = {
            "owner_id": req.owner_id,
            "agent_id": agent_id,
            "provider": MUSE_PROVIDER,
            "execution_target": MUSE_EXECUTION_TARGET,
            "project_id": req.project_id,
            "title": req.title,
            "agent_revision_id": revision_id,
            "allowed_capabilities": list(REMOTE_SESSION_CAPABILITIES),
            "route": route,
        }
        if role_context is not None:
            context_tuple.update(
                {
                    "role_context_mode": role_context.mode,
                    "role_context_schema_version": role_context.context_schema_version,
                    "role_context_agent_id": role_context.agent_id,
                    "role_context_agent_revision_id": role_context.agent_revision_id,
                    "role_context_sha256": role_context.role_context_sha256,
                }
            )
            deployment_material["role_context"] = {
                "mode": role_context.mode,
                "context_schema_version": role_context.context_schema_version,
                "agent_id": role_context.agent_id,
                "agent_revision_id": role_context.agent_revision_id,
                "role_context_sha256": role_context.role_context_sha256,
            }
        context_tuple["deployment_fingerprint"] = _json_hash(deployment_material)
        context = {CLI_DEVELOPMENT_CONTEXT_KEY: context_tuple}
        policy = cli_development_policy(self.config)

        async def validated_receipt(db: Any, row: Any) -> dict[str, Any]:
            current = self._context(row)
            if (
                getattr(row, "deleted_at", None) is not None
                or str(getattr(row, "user_id", "")) != req.owner_id
                or not self._wire_create_fingerprint_matches(
                    req, current, wire_fingerprint
                )
            ):
                raise CLIDevelopmentSessionConflict(
                    "session idempotency key was reused with a different request",
                    code="session_idempotency_conflict",
                )
            if str(current.get("admission_state") or "") != "ready":
                raise CLIDevelopmentSessionConflict(
                    "remote session admission is incomplete; use a new idempotency key",
                    code="session_admission_incomplete",
                )
            if (
                str(current.get("agent_id") or "") != agent_id
                or str(current.get("agent_revision_id") or "") != revision_id
                or str(getattr(row, "agent_id", "") or "") != agent_id
                or str(current.get("role_context_mode") or "raw")
                != req.role_context_mode
                or str(current.get("role_context_sha256") or "")
                != str(role_context.role_context_sha256 if role_context else "")
            ):
                raise CLIDevelopmentSessionConflict(
                    "session idempotency key was reused with a different fixed Agent context",
                    code="session_idempotency_conflict",
                )
            binding = await self._binding_for_row(db, row)
            if str(_binding_value(binding, "agent_revision_id", "")) != revision_id:
                raise CLIDevelopmentSessionConflict(
                    "remote session binding revision changed",
                    code="agent_revision_stale",
                )
            bound_route = _assert_route(
                binding, provider=MUSE_PROVIDER, model=None, effort=None
            )
            if role_context is not None:
                _build_pinned_role_context(binding, current)
            binding_id = str(
                _binding_value(binding, "binding_id")
                or _binding_value(binding, "id")
                or ""
            )
            binding_hash = str(_binding_value(binding, "snapshot_hash") or "")
            if (
                not binding_id
                or not binding_hash
                or str(current.get("binding_id") or "") != binding_id
                or str(current.get("binding_snapshot_hash") or "") != binding_hash
                or current.get("route") != bound_route
            ):
                raise CLIDevelopmentSessionConflict(
                    "remote session binding proof is incomplete",
                    code="agent_binding_proof_missing",
                )
            return await self._session_projection(
                row, policy=policy, owner_id=req.owner_id, created=False
            )

        db = await self._session()
        try:
            existing = (await db.execute(select(ConversationSession).where(ConversationSession.id == session_id).with_for_update())).scalars().first()
            if existing is not None:
                return await validated_receipt(db, existing)
            row = ConversationSession(
                id=session_id,
                user_id=req.owner_id,
                character_name="cli_development",
                title=req.title,
                context=context,
                message_count=0,
                is_active=True,
                project_id=uuid.UUID(req.project_id) if req.project_id else None,
                agent_id=uuid.UUID(agent_id),
                session_start=self._clock(),
                last_activity=self._clock(),
                development_status="waiting_for_user",
            )
            db.add(row)
            db.add(ConversationParticipant(session_id=session_id, participant_type="user", participant_id=req.owner_id, role="owner", status="joined", auto_respond=False, participant_metadata={}))
            await db.flush()

            # Persist the canonical Agent binding in the same transaction as
            # the deterministic session row. A crash cannot leave a committed
            # "creating" receipt that a duplicate request could mistake for a
            # bound session.
            binding = await pin_turn_binding(
                db_session=db,
                session_id=str(session_id),
                agent_id=agent_id,
                agent_revision_id=revision_id,
                actor_user_id=req.owner_id,
                actor_role=req.actor_role,
                config=self.config if _remote_config_snapshot is None else _remote_config_snapshot,
            )
            if str(_binding_value(binding, "agent_revision_id", "")) != revision_id:
                raise CLIDevelopmentSessionConflict(
                    "Exact AgentRevision binding is unavailable",
                    code="agent_revision_binding_required",
                )
            bound_route = _assert_route(
                binding, provider=MUSE_PROVIDER, model=None, effort=None
            )
            if role_context is not None:
                _build_pinned_role_context(binding, context_tuple)
            binding_id = str(
                _binding_value(binding, "binding_id")
                or _binding_value(binding, "id")
                or ""
            )
            binding_hash = str(_binding_value(binding, "snapshot_hash") or "")
            if not binding_id or not binding_hash:
                raise CLIDevelopmentSessionConflict(
                    "immutable Agent binding proof is incomplete",
                    code="agent_binding_proof_missing",
                )
            ready_context = copy.deepcopy(context_tuple)
            ready_context.update(
                {
                    "binding_id": binding_id,
                    "binding_snapshot_hash": binding_hash,
                    "route": bound_route,
                    "status": "ready",
                    "admission_state": "ready",
                }
            )
            row.context = {CLI_DEVELOPMENT_CONTEXT_KEY: ready_context}
            await db.commit()
            return await self._session_projection(
                row, policy=policy, owner_id=req.owner_id, created=True
            )
        except IntegrityError as exc:
            await self._rollback_async(db)
            if not _is_unique_integrity_error(exc):
                raise CLIDevelopmentSessionStorageError("remote session admission could not be persisted", code="session_admission_storage_error") from None
            winner_db = await self._session()
            try:
                winner = await winner_db.get(ConversationSession, session_id)
                if winner is None:
                    raise CLIDevelopmentSessionConflict("remote session admission could not be reconciled", code="session_admission_unavailable")
                return await validated_receipt(winner_db, winner)
            finally:
                await self._close(winner_db)
        except CLIDevelopmentSessionError:
            await self._rollback_async(db)
            raise
        except ConversationAgentConflictError as exc:
            await self._rollback_async(db)
            raise CLIDevelopmentSessionConflict(
                "Agent binding admission is stale",
                code=str(getattr(exc, "code", "") or "agent_revision_stale"),
            ) from exc
        except ConversationAgentValidationError as exc:
            await self._rollback_async(db)
            code = str(getattr(exc, "code", "") or "")
            raise CLIDevelopmentSessionConflict(
                "Agent binding admission failed",
                code=code or "agent_binding_required",
            ) from exc
        except Exception as exc:
            await self._rollback_async(db)
            raise CLIDevelopmentSessionForbidden(
                "Agent binding could not be persisted", code="agent_binding_denied"
            ) from exc
        finally:
            await self._close(db)
    # edition:personal end personal-ai

    async def create_session(self, request: Any = None, *, _remote_config_snapshot: Any = None, **kwargs: Any) -> dict[str, Any]:
        req = CreateCLIDevelopmentSessionRequest.from_value(request, **kwargs)
        wire_fingerprint = self._wire_create_fingerprint(req)
        session_id = self._session_identity(req.owner_id, req.idempotency_key)
        # A committed ready receipt is returned from its wire identity before
        # re-resolving mutable deployment policy/Agent state.  This is the
        # lost-response/idempotency path; creating admission remains eligible
        # for the guarded reconciliation below.
        early_db = await self._session()
        try:
            existing = (await early_db.execute(select(ConversationSession).where(ConversationSession.id == session_id).with_for_update())).scalars().first()
            if existing is not None:
                current = self._context(existing)
                if getattr(existing, "deleted_at", None) is not None:
                    raise CLIDevelopmentSessionConflict("session idempotency key is tombstoned", code="session_idempotency_conflict")
                if str(getattr(existing, "user_id", "")) != req.owner_id:
                    raise CLIDevelopmentSessionConflict("session idempotency key was reused with a different request", code="session_idempotency_conflict")
                # Managed contexts need a freshly resolved immutable Revision
                # and digest before replay. Remote targets also resolve their server-owned
                # route and binding atomically before returning a receipt.
                if (
                    req.role_context_mode != "agent_role"
                    and req.provider != REMOTE_PROVIDER
                    and req.agent_revision_id is None
                ):
                    if not self._wire_create_fingerprint_matches(
                        req, current, wire_fingerprint
                    ):
                        raise CLIDevelopmentSessionConflict("session idempotency key was reused with a different request", code="session_idempotency_conflict")
                    if str(current.get("admission_state") or "") == "ready":
                        return await self._session_projection(existing, policy=cli_development_policy(self.config), owner_id=req.owner_id, created=False)
        finally:
            await self._close(early_db)
        # edition:personal begin personal-ai
        if req.provider == MUSE_PROVIDER:
            _remote_config_snapshot = await self._resolve_remote_config_snapshot(_remote_config_snapshot)
            return await self._create_remote_session(
                req,
                session_id=session_id,
                wire_fingerprint=wire_fingerprint,
                _remote_config_snapshot=_remote_config_snapshot,
            )
        # edition:personal end personal-ai
        policy, cwd = self._policy_for_request(owner_id=req.owner_id, agent_id=req.agent_id, working_directory=req.working_directory)
        permission_mode = self._resolve_permission_mode(
            policy, req.provider, req.permission_mode
        )

        # Validate the requested Agent and route before mutating a session.
        try:
            agent, revision = await self.agent_service.validate_agent_selection(
                agent_id=req.agent_id,
                actor_user_id=req.owner_id,
                actor_role=req.actor_role,
                project_id=req.project_id,
            )
        except CLIDevelopmentSessionError:
            raise
        except Exception as exc:
            raise CLIDevelopmentSessionForbidden("Agent selection is not authorized", code="agent_selection_denied") from exc
        revision_id = str(getattr(revision, "id", None) or "")
        agent_id = str(getattr(agent, "id", None) or req.agent_id)
        if req.agent_revision_id is not None and revision_id != req.agent_revision_id:
            raise CLIDevelopmentSessionConflict(
                "Requested AgentRevision is stale", code="agent_revision_stale"
            )
        effective_revision_id = req.agent_revision_id
        if effective_revision_id is None and req.role_context_mode == "agent_role":
            if not revision_id:
                raise CLIDevelopmentSessionConflict(
                    "Validated AgentRevision is unavailable",
                    code="agent_revision_binding_required",
                )
            # The validated revision becomes this admission's immutable pin;
            # the caller request stays untouched for wire identity.
            effective_revision_id = revision_id
        if effective_revision_id is not None and not callable(
            getattr(self.agent_service, "pin_turn_binding", None)
        ):
            raise CLIDevelopmentSessionUnavailable(
                "Exact AgentRevision admission is unavailable",
                code="agent_revision_pin_unavailable",
            )
        # Build the expected immutable snapshot once. bind_session_agent will
        # create the persisted row and is checked again after the lock.
        role_context: AgentRoleContext | None = None
        try:
            expected_snapshot = AgentExecutionBindingSnapshot.from_revision(
                session_id=session_id,
                agent=agent,
                revision=revision,
                config=self.config,
                created_by=req.owner_id,
            )
            route = _assert_route(expected_snapshot, provider=req.provider, model=req.model, effort=req.effort)
            if req.role_context_mode == "agent_role":
                role_context = _build_pinned_role_context(expected_snapshot)
                wire_fingerprint = self._wire_create_fingerprint(
                    req,
                    role_context_sha256=role_context.role_context_sha256,
                    resolved_agent_revision_id=effective_revision_id,
                )
        except CLIDevelopmentSessionError:
            raise
        except ConversationAgentValidationError as exc:
            raise CLIDevelopmentSessionConflict("Agent route is unavailable", code="agent_route_unavailable") from exc
        except Exception as exc:
            raise CLIDevelopmentSessionConflict("Agent route is unavailable", code="agent_route_unavailable") from exc
        if (
            req.allowed_capabilities != CLI_DEVELOPMENT_CAPABILITIES
            and req.provider not in {"claude", "claude-cli", "claudecode"}
        ):
            raise CLIDevelopmentSessionInvalid("narrowed capabilities are only enforceable for the Claude provider", code="allowed_capabilities_unsupported_provider")
        authority_revision_id = effective_revision_id or revision_id
        authority = await self._resolve_authority(agent_id=agent_id, revision_id=authority_revision_id, project_id=req.project_id, capabilities=req.allowed_capabilities, managed_backend=False, actor_user_id=req.owner_id, permission_controls_snapshot=True)
        context_tuple = self._context_tuple(owner_id=req.owner_id, agent_id=agent_id, provider=req.provider, model=req.model, effort=req.effort, working_directory=cwd, idempotency_key=req.idempotency_key, project_id=req.project_id, permission_mode=permission_mode, title=req.title, allowed_capabilities=req.allowed_capabilities)
        context_tuple["provider_cache_root"] = self._provider_cache_root(policy, req.provider)
        context_tuple["wire_request_fingerprint"] = wire_fingerprint
        deployment_material = {
            "owner_id": req.owner_id,
            "agent_id": agent_id,
            "provider": req.provider,
            "model": req.model,
            "effort": req.effort,
            "working_directory": cwd,
            "project_id": req.project_id,
            "permission_mode": permission_mode,
            "title": req.title,
            "allowed_capabilities": list(req.allowed_capabilities),
            "provider_cache_root": context_tuple["provider_cache_root"],
        }
        if effective_revision_id is not None:
            context_tuple["agent_revision_id"] = revision_id
            deployment_material["agent_revision_id"] = revision_id
        if role_context is not None:
            context_tuple.update(
                {
                    "role_context_mode": role_context.mode,
                    "role_context_schema_version": role_context.context_schema_version,
                    "role_context_agent_id": role_context.agent_id,
                    "role_context_agent_revision_id": role_context.agent_revision_id,
                    "role_context_sha256": role_context.role_context_sha256,
                }
            )
            deployment_material["role_context"] = {
                "mode": role_context.mode,
                "context_schema_version": role_context.context_schema_version,
                "agent_id": role_context.agent_id,
                "agent_revision_id": role_context.agent_revision_id,
                "role_context_sha256": role_context.role_context_sha256,
            }
        context_tuple["deployment_fingerprint"] = _json_hash(deployment_material)
        context_tuple["route"] = route
        context_tuple["policy"] = policy.to_diagnostic(cwd=cwd, owner_id=req.owner_id)
        context_tuple["authority"] = authority
        context = {CLI_DEVELOPMENT_CONTEXT_KEY: context_tuple}

        async def exact_receipt_binding(db: Any, row: Any, current: Mapping[str, Any]) -> Any:
            if str(current.get("admission_state") or "") != "ready":
                raise CLIDevelopmentSessionConflict(
                    "Exact AgentRevision admission is incomplete",
                    code="session_admission_incomplete",
                )
            if (
                str(current.get("agent_revision_id") or "") != str(effective_revision_id)
                or str(getattr(row, "agent_id", "") or "") != agent_id
            ):
                raise CLIDevelopmentSessionConflict(
                    "session idempotency key was reused with a different exact Agent context",
                    code="session_idempotency_conflict",
                )
            try:
                exact_binding = await self._binding_for_row(db, row)
            except Exception as exc:
                raise CLIDevelopmentSessionConflict(
                    "immutable exact Agent binding is unavailable",
                    code="agent_revision_binding_required",
                ) from exc
            if str(_binding_value(exact_binding, "agent_revision_id", "")) != str(effective_revision_id):
                raise CLIDevelopmentSessionConflict(
                    "session idempotency key has a different AgentRevision binding",
                    code="session_idempotency_conflict",
                )
            exact_route = _assert_route(
                exact_binding, provider=req.provider, model=req.model, effort=req.effort
            )
            if role_context is not None:
                _build_pinned_role_context(exact_binding, current)
            exact_binding_id = str(
                _binding_value(exact_binding, "binding_id")
                or _binding_value(exact_binding, "id")
                or ""
            )
            exact_binding_hash = str(_binding_value(exact_binding, "snapshot_hash") or "")
            if (
                not exact_binding_id
                or not exact_binding_hash
                or str(current.get("binding_id") or "") != exact_binding_id
                or str(current.get("binding_snapshot_hash") or "") != exact_binding_hash
                or current.get("route") != exact_route
                or exact_route != route
            ):
                raise CLIDevelopmentSessionConflict(
                    "immutable exact Agent binding proof is incomplete or changed",
                    code="agent_binding_proof_missing",
                )
            return exact_binding

        db = await self._session()
        try:
            existing = (await db.execute(select(ConversationSession).where(ConversationSession.id == session_id).with_for_update())).scalars().first()
            if existing is not None:
                current = self._context(existing)
                if str(getattr(existing, "user_id", "")) != req.owner_id or current.get("idempotency_digest") != context_tuple["idempotency_digest"] or not self._wire_create_fingerprint_matches(req, current, wire_fingerprint):
                    raise CLIDevelopmentSessionConflict("session idempotency key belongs to another request", code="session_idempotency_conflict")
                for fixed_key in ("agent_id", "provider", "model", "effort", "working_directory", "project_id", "permission_mode", "role_context_mode", "role_context_sha256"):
                    if str(current.get(fixed_key) or "") != str(context_tuple.get(fixed_key) or ""):
                        raise CLIDevelopmentSessionConflict("session idempotency key was reused with a different fixed route", code="session_idempotency_conflict")
                if effective_revision_id is not None:
                    await exact_receipt_binding(db, existing, current)
                    return await self._session_projection(existing, policy=policy, owner_id=req.owner_id, created=False)
                binding = None
                try:
                    binding = await self._binding_for_row(db, existing)
                except Exception:
                    if str(current.get("admission_state") or "") != "creating":
                        raise CLIDevelopmentSessionConflict("immutable Agent binding is unavailable", code="agent_binding_required")
                    if effective_revision_id is not None:
                        # Exact-revision admission is atomic below. A committed
                        # creating row has no safe canonical exact binding to
                        # recover and must never fall back to latest.
                        raise CLIDevelopmentSessionConflict(
                            "Exact AgentRevision binding is unavailable",
                            code="agent_revision_binding_required",
                        )
                    # A process may have committed the deterministic session
                    # row immediately before crashing in the separate
                    # canonical bind transaction. Release this lock before
                    # retrying the idempotent bind; the next caller can
                    # safely complete admission instead of seeing ready.
                    await db.commit()
                    await self._close(db)
                    db = await self._session()
                    bind_result = await self.agent_service.bind_session_agent(
                        session_id=str(existing.id),
                        agent_id=str(current.get("agent_id") or agent_id),
                        actor_user_id=req.owner_id,
                        actor_role=req.actor_role,
                        expected_agent_id=str(existing.agent_id) if existing.agent_id else None,
                    )
                    binding = getattr(bind_result, "binding", None)
                    await self._close(db)
                    db = await self._session()
                    existing = (await db.execute(select(ConversationSession).where(ConversationSession.id == session_id).with_for_update())).scalars().first()
                    if existing is None:
                        raise CLIDevelopmentSessionNotFound()
                    if binding is None:
                        raise CLIDevelopmentSessionConflict("immutable Agent binding is unavailable", code="agent_binding_required")
                _assert_route(binding, provider=req.provider, model=req.model, effort=req.effort)
                if role_context is not None:
                    _build_pinned_role_context(binding, current)
                binding_id = str(_binding_value(binding, "binding_id") or _binding_value(binding, "id") or "")
                binding_hash = str(_binding_value(binding, "snapshot_hash") or "")
                if not binding_id or not binding_hash:
                    raise CLIDevelopmentSessionConflict("immutable Agent binding proof is incomplete", code="agent_binding_proof_missing")
                if str(current.get("admission_state") or "") == "creating" or not current.get("binding_id"):
                    current.update({"binding_id": binding_id, "binding_snapshot_hash": binding_hash, "agent_revision_id": revision_id, "route": route, "status": "ready", "admission_state": "ready"})
                    existing.context = {**_as_mapping(existing.context), CLI_DEVELOPMENT_CONTEXT_KEY: current}
                    await db.commit()
                return await self._session_projection(existing, policy=policy, owner_id=req.owner_id, created=False)
            row = ConversationSession(
                id=session_id,
                user_id=req.owner_id,
                character_name="cli_development",
                title=req.title,
                context=context,
                message_count=0,
                is_active=True,
                project_id=uuid.UUID(req.project_id) if req.project_id else None,
                # Bind through ConversationAgentService after the row exists;
                # setting this before its CAS path would make
                # ``expected_agent_id=None`` look stale.
                agent_id=(uuid.UUID(agent_id) if effective_revision_id is not None else None),
                session_start=self._clock(),
                last_activity=self._clock(),
                development_status="waiting_for_user",
            )
            db.add(row)
            db.add(ConversationParticipant(session_id=session_id, participant_type="user", participant_id=req.owner_id, role="owner", status="joined", auto_respond=False, participant_metadata={}))
            await db.flush()
            if effective_revision_id is not None:
                exact_binding = await self.agent_service.pin_turn_binding(
                    db_session=db,
                    session_id=str(session_id),
                    agent_id=agent_id,
                    agent_revision_id=effective_revision_id,
                    actor_user_id=req.owner_id,
                    actor_role=req.actor_role,
                    config=self.config,
                )
                exact_route = _assert_route(
                    exact_binding,
                    provider=req.provider,
                    model=req.model,
                    effort=req.effort,
                )
                if role_context is not None:
                    _build_pinned_role_context(exact_binding, context_tuple)
                binding_id = str(
                    _binding_value(exact_binding, "binding_id")
                    or _binding_value(exact_binding, "id")
                    or ""
                )
                binding_hash = str(_binding_value(exact_binding, "snapshot_hash") or "")
                if (
                    str(_binding_value(exact_binding, "agent_revision_id") or "")
                    != effective_revision_id
                    or not binding_id
                    or not binding_hash
                ):
                    raise CLIDevelopmentSessionConflict(
                        "Exact AgentRevision binding proof is incomplete",
                        code="agent_revision_binding_required",
                    )
                ready_context = copy.deepcopy(context_tuple)
                ready_context.update(
                    {
                        "binding_id": binding_id,
                        "binding_snapshot_hash": binding_hash,
                        "agent_revision_id": effective_revision_id,
                        "route": exact_route,
                        "status": "ready",
                        "admission_state": "ready",
                    }
                )
                row.context = {CLI_DEVELOPMENT_CONTEXT_KEY: ready_context}
            await db.commit()
            if effective_revision_id is not None:
                return await self._session_projection(
                    row, policy=policy, owner_id=req.owner_id, created=True
                )
        except CLIDevelopmentSessionError:
            await self._rollback_async(db)
            raise
        except ConversationAgentConflictError as exc:
            await self._rollback_async(db)
            raise CLIDevelopmentSessionConflict(
                "Agent binding admission is stale",
                code=str(getattr(exc, "code", "") or "agent_revision_stale"),
            ) from exc
        except ConversationAgentValidationError as exc:
            await self._rollback_async(db)
            code = str(getattr(exc, "code", "") or "")
            raise CLIDevelopmentSessionConflict(
                "Agent binding admission failed",
                code=code or "agent_binding_required",
            ) from exc
        except IntegrityError as exc:
            await self._rollback_async(db)
            if not _is_unique_integrity_error(exc):
                raise CLIDevelopmentSessionStorageError("session admission could not be persisted", code="session_admission_storage_error") from None
            # The deterministic PK is the cross-process creation fence. Read
            # the winner and return it only after comparing the owner/digest.
            winner_db = await self._session()
            try:
                winner = await winner_db.get(ConversationSession, session_id)
                if winner is None:
                    raise exc
                current = self._context(winner)
                if str(getattr(winner, "user_id", "")) != req.owner_id or current.get("idempotency_digest") != context_tuple["idempotency_digest"] or not self._wire_create_fingerprint_matches(req, current, wire_fingerprint):
                    raise CLIDevelopmentSessionConflict("session idempotency key conflict", code="session_idempotency_conflict")
                for fixed_key in ("agent_id", "provider", "model", "effort", "working_directory", "project_id", "permission_mode", "role_context_mode", "role_context_sha256"):
                    if str(current.get(fixed_key) or "") != str(context_tuple.get(fixed_key) or ""):
                        raise CLIDevelopmentSessionConflict("session idempotency key was reused with a different fixed route", code="session_idempotency_conflict")
                if effective_revision_id is not None:
                    await exact_receipt_binding(winner_db, winner, current)
                return await self._session_projection(winner, policy=policy, owner_id=req.owner_id, created=False)
            finally:
                await self._close(winner_db)
        finally:
            await self._close(db)

        # bind_session_agent owns its transaction so its immutable row is
        # protected by the canonical CAS/ACL path rather than a local copy.
        try:
            result = await self.agent_service.bind_session_agent(
                session_id=str(session_id), agent_id=agent_id, actor_user_id=req.owner_id, actor_role=req.actor_role, expected_agent_id=None,
            )
        except Exception as exc:
            raise CLIDevelopmentSessionForbidden("Agent binding could not be persisted", code="agent_binding_denied") from exc
        binding = getattr(result, "binding", None)
        if binding is None:
            raise CLIDevelopmentSessionConflict("immutable Agent binding is missing", code="agent_binding_required")
        bound_route = _assert_route(binding, provider=req.provider, model=req.model, effort=req.effort)
        if role_context is not None:
            _build_pinned_role_context(binding, context_tuple)
        binding_id = str(_binding_value(binding, "binding_id") or _binding_value(binding, "id") or "")
        binding_hash = str(_binding_value(binding, "snapshot_hash") or "")
        if not binding_id or not binding_hash:
            raise CLIDevelopmentSessionConflict("immutable Agent binding proof is incomplete", code="agent_binding_proof_missing")
        db = await self._session()
        try:
            row = (await db.execute(select(ConversationSession).where(ConversationSession.id == session_id).with_for_update())).scalars().first()
            if row is None:
                raise CLIDevelopmentSessionNotFound()
            current = self._context(row)
            current.update({"binding_id": binding_id, "binding_snapshot_hash": binding_hash, "agent_revision_id": revision_id, "route": bound_route, "status": "ready", "admission_state": "ready"})
            row.context = {**_as_mapping(row.context), CLI_DEVELOPMENT_CONTEXT_KEY: current}
            await db.commit()
            return await self._session_projection(row, policy=policy, owner_id=req.owner_id, created=True)
        finally:
            await self._close(db)

    async def _session_projection(
        self, row: Any, *, policy: CLIDevelopmentPolicy, owner_id: str, created: bool,
    ) -> dict[str, Any]:
        context = self._context(row)
        remote = self._is_remote_context(context)
        return {
            "session_id": str(row.id), "owner_id": owner_id,
            "agent_id": context.get("agent_id") or str(getattr(row, "agent_id", "")),
            "agent_revision_id": context.get("agent_revision_id"),
            "binding_id": context.get("binding_id"),
            "binding_snapshot_hash": context.get("binding_snapshot_hash"),
            "provider": context.get("provider"), "model": context.get("model"),
            "effort": context.get("effort", ""), "working_directory": context.get("working_directory"),
            "role_context_mode": context.get("role_context_mode") or "raw",
            "role_context_sha256": context.get("role_context_sha256"),
            "execution_target": context.get("execution_target") or "local_cli",
            "local_filesystem": not remote, "sandbox": "remote_uncontrolled" if remote else "trusted_windows",
            "status": "ready", "created": created,
            "policy": ({"execution_target": REMOTE_EXECUTION_TARGET, "local_filesystem": False,
                        "sandbox": "remote_uncontrolled"} if remote else
                       policy.to_diagnostic(cwd=context.get("working_directory"), owner_id=owner_id)),
        }

    async def _project_session_turn(self, projection: dict[str, Any], *, session_id: str, owner_id: str) -> dict[str, Any]:
        # edition:personal begin free-team
        from .cli_session_cards import latest
        _with_latest_turn(projection, await latest(_board(), session_id=session_id, owner_id=owner_id))
        # edition:personal end free-team
        return projection

    async def get_session(self, session_id: Any, *, owner_id: str) -> dict[str, Any]:
        sid = _safe_uuid(session_id)
        if sid is None:
            raise CLIDevelopmentSessionInvalid("invalid session_id", code="invalid_session_id")
        owner = _identifier(owner_id, field_name="owner_id")
        db = await self._session()
        try:
            row = await db.get(ConversationSession, uuid.UUID(sid))
            if row is None or getattr(row, "deleted_at", None) is not None:
                raise CLIDevelopmentSessionNotFound()
            if str(row.user_id) != owner:
                raise CLIDevelopmentSessionForbidden("session owner mismatch", code="session_owner_mismatch")
            policy = cli_development_policy(self.config)
            projection = await self._session_projection(row, policy=policy, owner_id=owner, created=False)
        finally:
            await self._close(db)
        # The turn lookup opens its own session and rechecks ownership.
        return await self._project_session_turn(projection, session_id=sid, owner_id=owner)


    # edition:personal begin personal-ai
    async def reconnect(self, session_id: Any, *, owner_id: str) -> dict[str, Any]:
        from .cli_session_cards import CLISessionConflict, reconnect_muse, session_status

        sid = _safe_uuid(session_id)
        if sid is None:
            raise CLIDevelopmentSessionInvalid("invalid session_id", code="invalid_session_id")
        owner = _identifier(owner_id, field_name="owner_id")
        try:
            card, accepted = await reconnect_muse(_board(), session_id=sid, owner_id=owner)
        except CLISessionConflict as exc:
            raise CLIDevelopmentSessionConflict(str(exc), code=exc.code) from None
        return {"session_id": sid, "card_id": str(card.id), "accepted": accepted, "status": session_status(card.status)}
    # edition:personal end personal-ai

    async def send(self, session_id: Any, request: Any = None, **kwargs: Any) -> dict[str, Any]:
        from .cli_session_cards import CLISessionConflict, submit

        sid = _safe_uuid(session_id)
        if sid is None:
            raise CLIDevelopmentSessionInvalid("invalid session_id", code="invalid_session_id")
        req = SendCLIDevelopmentSessionRequest.from_value(request, **kwargs)
        try:
            card = await submit(_board(), session_id=sid, owner_id=req.owner_id,
                                content=req.content, send_key=req.send_key)
        except CLISessionConflict as exc:
            raise CLIDevelopmentSessionConflict(str(exc), code=exc.code) from None
        return _with_latest_turn({"session_id": sid, "accepted": True}, card)

    async def list_events(self, session_id: Any, *, owner_id: str, after_cursor: str | None = None, limit: int = 100) -> dict[str, Any]:
        from .cli_session_cards import events

        sid = _safe_uuid(session_id)
        if sid is None:
            raise CLIDevelopmentSessionInvalid("invalid session_id", code="invalid_session_id")
        owner = _identifier(owner_id, field_name="owner_id")
        count = max(1, min(int(limit or 100), 500))
        try:
            rows, live = await events(_board(), session_id=sid, owner_id=owner, after=after_cursor, limit=count + 1)
        except ValueError:
            raise CLIDevelopmentSessionInvalid("invalid event cursor", code="invalid_event_cursor") from None
        page = rows[:count]
        next_cursor = page[-1]["event_id"] if page else after_cursor
        return {"session_id": sid, "events": page, "live_output": live,
                "next_cursor": next_cursor, "has_more": len(rows) > count}

    async def cancel(self, session_id: Any, card_id: Any, *, owner_id: str) -> dict[str, Any]:
        from .cli_session_cards import cancel

        sid, card_id = _safe_uuid(session_id), _safe_uuid(card_id)
        if sid is None or card_id is None:
            raise CLIDevelopmentSessionInvalid("invalid session or card id", code="invalid_id")
        owner = _identifier(owner_id, field_name="owner_id")
        card, requested = await cancel(_board(), session_id=sid, owner_id=owner, card_id=card_id)
        return _with_latest_turn({"session_id": sid, "accepted": requested, "cancel_requested": requested}, card)

    async def list_sessions(self, *, owner_id: str, limit: int = 100, status: str | None = None) -> list[dict[str, Any]]:
        owner = _identifier(owner_id, field_name="owner_id")
        limit = max(1, min(int(limit or 100), 500))
        db = await self._session()
        try:
            from ..memory.models import KanbanCard
            from .cli_session_cards import turns

            rows = (await db.scalars(select(ConversationSession).where(
                ConversationSession.user_id == owner, ConversationSession.deleted_at.is_(None),
                ConversationSession.context[CLI_DEVELOPMENT_CONTEXT_KEY]["provider"].as_string().is_not(None),
            ).order_by(desc(ConversationSession.last_activity), desc(ConversationSession.id)))).all()
            query = turns(owner).distinct(KanbanCard.source_ref).order_by(
                KanbanCard.source_ref, KanbanCard.created_at.desc(), KanbanCard.id.desc())
            newest = {card.source_ref: card for card in await db.scalars(query)}
            policy = cli_development_policy(self.config)
            selected: list[dict[str, Any]] = []
            for row in rows:
                projection = _with_latest_turn(await self._session_projection(
                    row, policy=policy, owner_id=owner, created=False), newest.get(str(row.id)))
                if status is None or projection["status"] == status:
                    selected.append(projection)
                if len(selected) == limit:
                    break
            return selected
        finally:
            await self._close(db)


__all__ = [
    "CLI_DEVELOPMENT_CONTEXT_KEY",
    "CLI_DEVELOPMENT_CAPABILITIES",
    "normalize_cli_capabilities",
    "pinned_cli_capabilities",
    "CLIDevelopmentPolicy",
    "CreateCLIDevelopmentSessionRequest",
    "SendCLIDevelopmentSessionRequest",
    "CLIDevelopmentSessionError",
    "CLIDevelopmentSessionNotFound",
    "CLIDevelopmentSessionForbidden",
    "CLIDevelopmentSessionConflict",
    "CLIDevelopmentSessionInvalid",
    "CLIDevelopmentSessionUnavailable",
    "cli_development_policy",
    "canonical_windows_cwd",
    "CLIDevelopmentSessionService",
    "REMOTE_SESSION_CAPABILITIES",
]
