"""Offline-safe Muse CLI remote-agent execution boundary.

This module intentionally stops at the provider boundary.  The Job engine and
executor layer own routing and durable state; they are not imported here.  Callers inject
small ports for credential resolution, the provider state root, and the
side-thread binding store.

Muse is a remote native agent reached through a local ``muse-cli`` client.  A
successful local process therefore never proves that a remote turn was
accepted or completed.  The adapter only reports completion after a strict
history correlation has observed the nonce-bearing user event, a related
assistant response, and an explicit terminal event.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import hashlib
import inspect
import json
import logging
import os
import sys
import re
import subprocess
import time
import uuid
from functools import wraps
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol, TypeAlias

from src.runtime_paths import HOME_ROOT
from ..utils.subprocess_env import build_aoitalk_subprocess_env
from .shared_resources.muse import muse_section
from .muse_cli_diagnostics import (
    CONNECT_STAGES,
    build_cause,
    classify_cli_stderr,
    closed_exception_type,
    command_label,
    sanitize_cli_failure_diagnostic,
    sanitize_cause,
    sanitize_stderr_tail,
)

@dataclass
class ExecutionOutcome:
    classification: str = "succeeded"
    success: bool | None = None
    result_summary: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    domain_ref: str | None = None
    domain_status: str | None = None
    result: Mapping[str, Any] | None = None
    evidence: Sequence[Mapping[str, Any]] = ()
    usage: Mapping[str, Any] | None = None
    retry_after_seconds: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


logger = logging.getLogger(__name__)


MUSE_CLI_EXECUTABLE = "muse-cli"
MUSE_CLI_VERSION = "0.3.2"
MUSE_PROVIDER = "muse-remote"
MUSE_EXECUTION_TARGET = "remote_muse"
MUSE_ADAPTER_KEY = "remote_agent_turn"
REMOTE_AGENT_DELEGATE = "remote_agent_delegate"

MAX_MUSE_TEXT_CHARS = 24_000
# Keep provider input and recovered output limits independent: send input still
# has to fit the pinned Muse CLI/Windows argv contract, while terminal history
# replies can contain bounded source artifacts larger than a prompt.
MAX_MUSE_OUTPUT_CHARS = 128_000
MAX_WINDOWS_ARG_CHARS = 32_000
# The pinned muse-cli v0.3.2 has no text limit of its own, but its transport
# does: ``muse_cli/gateway.py`` serialises the chat.stream params with
# ``json.dumps(body).encode()`` (ASCII escaping, so one non-ASCII BMP character
# costs six bytes) and ``_send_envelope`` sends them as one
# ``NoiseTransportFrame(total_chunks=1)``.  ``noise/connection.py`` refuses to
# encrypt more than ``MAX_MESSAGE_LEN = 65535`` bytes.  The binding input limit
# is therefore the encoded byte size of the text, not its character count.
MAX_MUSE_SEND_FRAME_BYTES = 65_535
# Protobuf envelopes, request path and headers, node/session identifiers and
# the remaining chat.stream params share the same frame with the text.
_MUSE_SEND_FRAME_RESERVE_BYTES = 4_096
MAX_MUSE_SEND_TEXT_BYTES = MAX_MUSE_SEND_FRAME_BYTES - _MUSE_SEND_FRAME_RESERVE_BYTES
MAX_HISTORY_EVENTS = 4_096
_HISTORY_OPTIONS = ("--limit", "200", "--raw")
MAX_ROLE_TEXT_CHARS = 16_000
MAX_WAIT_SECONDS = 600
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:/@+-]{1,256}$")

# v0.3.2's main and v0.3.2 tag have different ``is_reply`` implementations.
# Neither CLI helper proves completion: the tag may accept display_text_ready
# without a status, and main only checks that status is truthy.  The adapter
# requires the raw history payload to carry the exact terminal value.
_TERMINAL_STATES = frozenset({"completed"})
_NON_TERMINAL_STATES = frozenset(
    {"pending", "queued", "running", "started", "streaming", "in_progress", "processing"}
)
_MUSE_EVENT_NAMES = frozenset({"message.user", "message.assistant"})

# Durable binding states.  ``thread_create_pending`` is written before the
# remote session-start call, and the two turn states are written before the
# corresponding irreversible boundary.  A new adapter instance treats either
# pending state as read-only recovery work.
_THREAD_CREATE_PENDING = "thread_create_pending"
_TURN_PINNED = "turn_pinned"
_TURN_ATTEMPTED = "send_attempted"
_PENDING_THREAD_PREFIX = "pending-thread:"


class MuseError(RuntimeError):
    """Base class whose public representation is always a safe error code."""

    code = "muse_error"

    def __init__(self, code: str | None = None, *, timed_out: bool = False) -> None:
        self.code = _safe_code(code or self.code)
        self.timed_out = bool(timed_out)
        # Safe process evidence: the cause remains closed-vocabulary while
        # stderr_evidence holds only a separately redacted bounded tail.
        self.command: str | None = None
        self.returncode: int | None = None
        self.duration_ms: int | None = None
        self.diagnostics: Mapping[str, Any] | None = None
        self.cause_type: str | None = None
        self.stderr_evidence: Mapping[str, Any] | None = None
        super().__init__(self.code)


class MuseInputError(MuseError):
    code = "invalid_input"


class MuseContractError(MuseError):
    code = "cli_contract_mismatch"


class MuseCredentialError(MuseError):
    code = "credential_unavailable"


class MuseAuthorizationError(MuseError):
    code = "remote_authentication_failed"


class MuseGatewayError(MuseError):
    code = "remote_gateway_error"


class MuseTimeoutError(MuseError):
    code = "remote_timeout"

    def __init__(self, code: str | None = None) -> None:
        super().__init__(code, timed_out=True)


class MuseProtocolError(MuseError):
    code = "invalid_provider_response"


class MuseBindingError(MuseError):
    code = "thread_binding_invalid"


class MuseProcessError(MuseError):
    code = "cli_process_failed"


class MuseErrorCode:
    """Stable safe code names used by adapter outcomes."""

    INVALID_INPUT = "invalid_input"
    CLI_CONTRACT_MISMATCH = "cli_contract_mismatch"
    CLI_UNAVAILABLE = "cli_unavailable"
    CREDENTIAL_UNAVAILABLE = "credential_unavailable"
    REMOTE_TARGET_DISABLED = "remote_target_disabled"
    REMOTE_AUTHENTICATION_FAILED = "remote_authentication_failed"
    REMOTE_VM_UNAVAILABLE = "remote_vm_unavailable"
    RATE_LIMITED = "remote_rate_limited"
    REMOTE_VM_UNBOUND = "remote_vm_unbound"
    REMOTE_CAPABILITY_REQUIRED = "remote_capability_required"
    REMOTE_LOCAL_CAPABILITY = "remote_local_capability_rejected"
    BINDING_STORE_UNAVAILABLE = "binding_store_unavailable"
    THREAD_BINDING_MISSING = "thread_binding_missing"
    THREAD_BINDING_MISMATCH = "thread_binding_mismatch"
    THREAD_BINDING_UNSAFE = "thread_binding_unsafe"
    THREAD_CREATE_UNCERTAIN = "thread_create_uncertain"
    THREAD_CREATE_FAILED = "thread_create_failed"
    BINDING_PERSIST_FAILED = "binding_persist_failed"
    BASELINE_HISTORY_UNAVAILABLE = "baseline_history_unavailable"
    INPUT_MISSING = "input_missing"
    INPUT_TOO_LONG = "input_too_long"
    SEND_ACCEPTANCE_UNCONFIRMED = "send_acceptance_unconfirmed"
    SEND_RESPONSE_UNCORRELATED = "send_response_uncorrelated"
    SEND_CANCELLED_LOCAL = "send_cancelled_local"
    OUTBOUND_GATE_REQUIRED = "outbound_privacy_gate_required"
    OUTBOUND_GATE_DENIED = "outbound_privacy_denied"
    DEDICATED_HOME_REQUIRED = "dedicated_home_required"
    ROLE_CONTEXT_INVALID = "role_context_invalid"
    ROLE_REVISION_MISMATCH = "role_revision_mismatch"
    CURRENT_AUTH_MISMATCH = "current_authorization_mismatch"


class MuseTurnStatus:
    """Stable turn-state values; connection health is reported separately."""

    NOT_SENT = "not_sent"
    BLOCKED = "blocked"
    UNCERTAIN = "uncertain"
    CONFIRMED = "confirmed"
    LOCAL_STOPPED = "local_stopped"


@dataclass(frozen=True)
class MuseProviderDescriptor:
    """Provider facts exposed to the common resolver when it is integrated."""

    provider: str = MUSE_PROVIDER
    adapter_key: str = MUSE_ADAPTER_KEY
    execution_target: str = MUSE_EXECUTION_TARGET
    version: str = MUSE_CLI_VERSION
    required_capabilities: tuple[str, ...] = (REMOTE_AGENT_DELEGATE,)
    local_filesystem: bool = False
    sandbox: str = "remote_uncontrolled"
    model_control: bool = False
    effort_control: bool = False
    cwd_control: bool = False
    command_execution: bool = False
    workspace_read: bool = False
    workspace_write: bool = False
    tool_free_control: bool = False
    native_persona_replacement: bool = False
    managed_role_delivery: str = "first_turn_user_prefix"
    role_adherence_guaranteed: bool = False
    supported_operations: tuple[str, ...] = ("session-start", "send", "history", "status", "wake")

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "adapter_key": self.adapter_key,
            "execution_target": self.execution_target,
            "version": self.version,
            "required_capabilities": list(self.required_capabilities),
            "local_filesystem": self.local_filesystem,
            "sandbox": self.sandbox,
            "model_control": self.model_control,
            "effort_control": self.effort_control,
            "cwd_control": self.cwd_control,
            "command_execution": self.command_execution,
            "workspace_read": self.workspace_read,
            "workspace_write": self.workspace_write,
            "tool_free_control": self.tool_free_control,
            "native_persona_replacement": self.native_persona_replacement,
            "managed_role_delivery": self.managed_role_delivery,
            "role_adherence_guaranteed": self.role_adherence_guaranteed,
            "supported_operations": list(self.supported_operations),
        }


MUSE_PROVIDER_DESCRIPTOR = MuseProviderDescriptor()
MUSE_REMOTE_PROVIDER_DESCRIPTOR = MUSE_PROVIDER_DESCRIPTOR
MUSE_EGRESS_DESCRIPTOR: Mapping[str, str] = {
    "action": "muse.session.send",
    "transport": "muse-cli",
    "destination": MUSE_EXECUTION_TARGET,
    "provider": MUSE_PROVIDER,
    "tool": MUSE_CLI_EXECUTABLE,
    "model": "",
}


@dataclass(frozen=True)
class MuseCredentialResolution:
    """Non-secret credential/target proof returned by the server-owned port.

    The resolver must already have opened or provisioned the provider config
    under ``state_root``.  This object never carries cookie contents or a
    cookie-file path.  Session integration supplies ``owner_id``, agent and
    revision identity, and a ConversationSession-backed target key to the
    resolver; the resolver returns the opaque ``credential_ref`` and private
    state-root/VM/node/auth identity used by this boundary.
    """

    owner_id: str
    credential_ref: str
    state_root: Path | str
    vm_id: str
    node_id: str | None = None
    auth_fingerprint: str = ""
    authenticated: bool = False
    remote_target_enabled: bool = False
    # These values are server-owned execution identity metadata.  They are
    # optional for old fixture ports, but when present they bind a persisted
    # thread to the selected agent/revision and target key.
    agent_id: str | None = None
    revision_id: str | None = None
    remote_target_key: str | None = None

    def normalized(self) -> "MuseCredentialResolution":
        owner = _bounded_identifier(self.owner_id)
        ref = _bounded_identifier(self.credential_ref)
        vm = _bounded_identifier(self.vm_id)
        node = _bounded_identifier(self.node_id) if self.node_id else None
        fingerprint = _safe_identity(self.auth_fingerprint)
        agent = _bounded_identifier(self.agent_id) if self.agent_id else None
        revision = _bounded_identifier(self.revision_id) if self.revision_id else None
        target_key = _bounded_identifier(self.remote_target_key) if self.remote_target_key else None
        if not owner or not ref or not vm or not fingerprint:
            raise MuseCredentialError()
        root = Path(self.state_root)
        if not root.is_absolute() or not root.is_dir():
            raise MuseCredentialError()
        return replace(
            self,
            owner_id=owner,
            credential_ref=ref,
            state_root=root,
            vm_id=vm,
            node_id=node,
            auth_fingerprint=fingerprint,
            authenticated=bool(self.authenticated),
            remote_target_enabled=bool(self.remote_target_enabled),
            agent_id=agent,
            revision_id=revision,
            remote_target_key=target_key,
        )


MuseRemoteTarget = MuseCredentialResolution


@dataclass(frozen=True)
class ManagedRoleContext:
    """Read-only output of the common role context builder."""

    mode: str
    context_schema_version: int
    agent_id: str
    revision_id: str
    role_context_sha256: str
    text: str

    @property
    def agent_revision_id(self) -> str:
        """Shared role-context wire name for the pinned revision."""

        return self.revision_id

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ManagedRoleContext":
        if str(value.get("mode") or "") != "agent_role":
            raise MuseInputError(MuseErrorCode.ROLE_CONTEXT_INVALID)
        try:
            version = int(value.get("context_schema_version"))
        except (TypeError, ValueError):
            raise MuseInputError(MuseErrorCode.ROLE_CONTEXT_INVALID) from None
        if version != 1:
            raise MuseInputError(MuseErrorCode.ROLE_CONTEXT_INVALID)
        agent_id = _bounded_identifier(value.get("agent_id"))
        # The shared immutable role-context wire uses ``agent_revision_id``.
        # Do not silently reinterpret a caller-selected ``revision_id`` alias
        # as authority for managed role delivery.
        revision_id = _bounded_identifier(value.get("agent_revision_id"))
        digest = _safe_hash(value.get("role_context_sha256"))
        text = str(value.get("text") or "")
        if not agent_id or not revision_id or not digest or not text or len(text) > MAX_ROLE_TEXT_CHARS:
            raise MuseInputError(MuseErrorCode.ROLE_CONTEXT_INVALID)
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != digest:
            raise MuseInputError(MuseErrorCode.ROLE_CONTEXT_INVALID)
        return cls(
            mode="agent_role",
            context_schema_version=version,
            agent_id=agent_id,
            revision_id=revision_id,
            role_context_sha256=digest,
            text=text,
        )


@dataclass(frozen=True)
class MuseBinding:
    """Pinned AoiTalk to Muse side-thread association."""

    owner_id: str
    credential_ref: str
    vm_id: str
    node_id: str | None
    thread_id: str
    auth_fingerprint: str
    role_mode: str = "raw"
    role_revision_id: str | None = None
    role_context_sha256: str | None = None
    turn_count: int = 0
    current_turn_nonce: str | None = None
    safe_to_send: bool = True
    state: str = "bound"
    agent_id: str | None = None
    revision_id: str | None = None
    remote_target_key: str | None = None
    # First recorded reason a binding became unsafe, as closed labels/numbers only.  Persisted so a
    # later reader can tell *why* without the (never stored) raw CLI output.
    unsafe_reason: str | None = None
    unsafe_cause: Mapping[str, Any] | None = None
    current_run_id: str | None = None
    # A digest-only acknowledgement receipt makes tool-loop settlement
    # idempotent across a crash between the binding write and the coordinator
    # journal update. It never contains the provider nonce itself.
    last_acknowledged_nonce_hash: str | None = None
    last_acknowledged_run_id: str | None = None
    previous_turn_nonces: tuple[str, ...] = ()

    def normalized(self) -> "MuseBinding":
        owner = _bounded_identifier(self.owner_id)
        ref = _bounded_identifier(self.credential_ref)
        vm = _bounded_identifier(self.vm_id)
        node = _bounded_identifier(self.node_id) if self.node_id else None
        thread = _bounded_identifier(self.thread_id)
        auth = _safe_identity(self.auth_fingerprint)
        role_mode = str(self.role_mode or "raw")
        revision = _bounded_identifier(self.role_revision_id) if self.role_revision_id else None
        digest = _safe_hash(self.role_context_sha256) if self.role_context_sha256 else None
        nonce = str(self.current_turn_nonce or "").strip() or None
        previous_nonces: list[str] = []
        for item in (self.previous_turn_nonces or ()):
            candidate = str(item or "").strip()
            if candidate and candidate != nonce and candidate not in previous_nonces:
                previous_nonces.append(candidate)
        agent_id = _bounded_identifier(self.agent_id) if self.agent_id else None
        binding_revision_id = _bounded_identifier(self.revision_id) if self.revision_id else None
        target_key = _bounded_identifier(self.remote_target_key) if self.remote_target_key else None
        run_id = _bounded_identifier(self.current_run_id) if self.current_run_id else None
        acknowledged_nonce_hash = (
            _safe_hash(self.last_acknowledged_nonce_hash)
            if self.last_acknowledged_nonce_hash
            else None
        )
        acknowledged_run_id = (
            _bounded_identifier(self.last_acknowledged_run_id)
            if self.last_acknowledged_run_id
            else None
        )
        if not all((owner, ref, vm, thread, auth)):
            raise MuseBindingError()
        if role_mode not in {"raw", "managed_role"}:
            raise MuseBindingError()
        if role_mode == "managed_role" and (not revision or not digest):
            raise MuseBindingError()
        try:
            count = max(0, int(self.turn_count))
        except (TypeError, ValueError):
            count = 0
        return replace(
            self,
            owner_id=owner,
            credential_ref=ref,
            vm_id=vm,
            node_id=node,
            thread_id=thread,
            auth_fingerprint=auth,
            role_mode=role_mode,
            role_revision_id=revision,
            role_context_sha256=digest,
            turn_count=count,
            current_turn_nonce=nonce,
            previous_turn_nonces=tuple(previous_nonces),
            safe_to_send=bool(self.safe_to_send),
            state=_bounded_identifier(self.state) or "bound",
            agent_id=agent_id,
            revision_id=binding_revision_id,
            remote_target_key=target_key,
            current_run_id=run_id,
            unsafe_reason=_safe_code(self.unsafe_reason) if self.unsafe_reason else None,
            unsafe_cause=sanitize_cause(self.unsafe_cause),
            last_acknowledged_nonce_hash=acknowledged_nonce_hash,
            last_acknowledged_run_id=acknowledged_run_id,
        )


@dataclass(frozen=True)
class MuseProcessResult:
    argv: tuple[str, ...]
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    duration_ms: int = 0
    # Closed-vocabulary reduction of stderr (see muse_cli_diagnostics); stderr itself is never kept.
    diagnostics: Mapping[str, Any] | None = None
    # Redacted, bounded stderr evidence is populated at the subprocess boundary.
    stderr_evidence: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class MuseSessionStart:
    thread_id: str
    vm_id: str | None = None
    node_id: str | None = None


@dataclass(frozen=True)
class MuseSendReceipt:
    send_attempted: bool
    acceptance: str = "acceptance_unconfirmed"
    returncode: int | None = None


@dataclass(frozen=True)
class MuseHistorySnapshot:
    events: tuple[Mapping[str, Any], ...]
    cursor: str | None = None
    vm_was_sleeping: bool = False


class MuseBindingStore(Protocol):
    """Small port for the common durable side-thread binding store."""

    async def get_binding(self, binding_key: str) -> MuseBinding | Mapping[str, Any] | None:
        ...

    async def persist_binding(self, binding_key: str, binding: MuseBinding) -> None:
        ...

    async def mark_unsafe(self, binding_key: str, *, reason: str, cause: Mapping[str, Any] | None = None) -> None:
        ...

    async def dispose(self, binding_key: str) -> None:
        ...


CredentialResolver: TypeAlias = Callable[..., Awaitable[Any] | Any]
StateRootResolver: TypeAlias = Callable[..., Awaitable[Any] | Any]
ProcessRunner: TypeAlias = Callable[..., Awaitable[MuseProcessResult] | MuseProcessResult]
EgressGate: TypeAlias = Callable[..., Awaitable[Any] | Any]


class InMemoryMuseBindingStore:
    """Fixture store only; production must inject the common durable store."""

    def __init__(self) -> None:
        self.bindings: dict[str, MuseBinding] = {}
        self.unsafe: dict[str, str] = {}

    async def get_binding(self, binding_key: str) -> MuseBinding | None:
        return self.bindings.get(str(binding_key))

    async def persist_binding(self, binding_key: str, binding: MuseBinding) -> None:
        self.bindings[str(binding_key)] = binding.normalized()

    async def mark_unsafe(self, binding_key: str, *, reason: str, cause: Mapping[str, Any] | None = None) -> None:
        key = str(binding_key)
        self.unsafe.setdefault(key, _safe_code(reason) or "unsafe")
        if key in self.bindings:
            current = self.bindings[key]
            # Only ever tightens: state/safe_to_send become unsafe, and the first recorded
            # reason/cause is kept (later failures do not overwrite the original evidence).
            self.bindings[key] = replace(
                current,
                safe_to_send=False,
                state="unsafe",
                unsafe_reason=current.unsafe_reason or _safe_code(reason),
                unsafe_cause=current.unsafe_cause or sanitize_cause(cause),
            )

    async def dispose(self, binding_key: str) -> None:
        key = str(binding_key)
        self.unsafe.pop(key, None)
        self.bindings.pop(key, None)


@dataclass
class _TurnRuntime:
    binding_key: str
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[Any] | None = None
    process_started: bool = False
    suspended: bool = False
    confirmed_turns: dict[str, tuple[str, str]] = field(default_factory=dict)


def managed_muse_cli_executable() -> str | None:
    """The muse-cli AoiTalk installs for itself (never one inside the repository)."""
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA", "")
        parts = ("Scripts", "muse-cli.exe")
    elif sys.platform == "darwin":
        root = str(Path.home() / "Library" / "Application Support")
        parts = ("bin", "muse-cli")
    else:
        root = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))
        parts = ("bin", "muse-cli")
    if not root or not Path(root).is_absolute():
        return None
    executable = Path(root) / "AoiTalk" / "runtimes" / "muse-cli" / MUSE_CLI_VERSION / "venv"
    executable = executable.joinpath(*parts).resolve()
    if executable.is_relative_to(HOME_ROOT):
        return None
    return str(executable)


_adapter_admitted = ContextVar("muse_adapter_admitted", default=False)
_remote_cli_called = ContextVar("muse_remote_cli_called", default=None)
_admitted_section: ContextVar[tuple[Any, Mapping[str, Any]] | None] = ContextVar(
    "muse_admitted_section", default=None
)


class MuseRemoteClient:
    """Shell-free client for the narrow, version-pinned Muse CLI surface."""

    _awake_roots: dict[tuple[str, str], float] = {}

    def __init__(
        self,
        *,
        executable: str = MUSE_CLI_EXECUTABLE,
        expected_version: str = MUSE_CLI_VERSION,
        process_runner: ProcessRunner | None = None,
        max_text_chars: int = MAX_MUSE_TEXT_CHARS,
        max_argv_chars: int = MAX_WINDOWS_ARG_CHARS,
        max_text_bytes: int = MAX_MUSE_SEND_TEXT_BYTES,
        verify_contract: bool = True,
    ) -> None:
        self.executable = str(executable or MUSE_CLI_EXECUTABLE)
        self.expected_version = str(expected_version or MUSE_CLI_VERSION)
        self.process_runner = process_runner or _default_process_runner
        self.max_text_chars = max(1, int(max_text_chars))
        self.max_argv_chars = max(1024, int(max_argv_chars))
        self.max_text_bytes = max(1, int(max_text_bytes))
        self.verify_contract = bool(verify_contract)
        self._validated_roots: set[str] = set()

    async def validate_contract(self, state_root: Path | str) -> dict[str, Any]:
        root = _validate_state_root(state_root)
        root_key = _path_key(root)
        if root_key in self._validated_roots:
            return {"version": self.expected_version, "help_validated": True}
        version_result = await self._invoke_raw([self.executable, "--version"], root, timeout=20.0)
        if version_result.returncode != 0:
            raise _error_from_process(version_result)
        version = _extract_version(version_result.stdout)
        if version != self.expected_version:
            raise MuseContractError()
        help_result = await self._invoke_raw([self.executable, "--help"], root, timeout=20.0)
        if help_result.returncode != 0:
            raise _error_from_process(help_result)
        root_help = help_result.stdout.casefold()
        # The v0.3.2 root parser advertises subcommands only.  The options
        # used by this adapter live on the corresponding subcommand parsers.
        if any(token not in root_help for token in ("session-start", "send", "history", "status", "wake")):
            raise MuseContractError()
        if any(token in root_help for token in ("--thread", "--raw", "--wait")):
            raise MuseContractError()
        history_help = await self._invoke_raw([self.executable, "history", "--help"], root, timeout=20.0)
        send_help = await self._invoke_raw([self.executable, "send", "--help"], root, timeout=20.0)
        if history_help.returncode != 0 or send_help.returncode != 0:
            raise MuseContractError()
        history_text = history_help.stdout.casefold()
        send_text = send_help.stdout.casefold()
        if any(token not in history_text for token in ("--thread", "--raw")):
            raise MuseContractError()
        if any(token not in send_text for token in ("--thread", "--wait")):
            raise MuseContractError()
        self._validated_roots.add(root_key)
        return {"version": version, "help_validated": True}

    async def session_start(self, *, state_root: Path | str, timeout_seconds: float = 30.0) -> MuseSessionStart:
        root = _validate_state_root(state_root)
        try:
            result = await self._invoke([self.executable, "session-start"], root, timeout_seconds)
        except MuseProcessError as exc:
            # A rejected WebSocket upgrade precedes session.start. Recover
            # only this boundary, never a lost creation reply or a sent turn.
            cause = exc.diagnostics or {}
            if (cause.get("stage") != "ws_connect" or cause.get("curl_code") != 22
                    or cause.get("http_status") not in {502, 503, 504}):
                raise
            await self.ensure_vm_awake(root, force=True)
            result = await self._invoke([self.executable, "session-start"], root, timeout_seconds)
        try:
            payload = _parse_json_payload(result.stdout, allow_empty=False)
            thread = _find_string(payload, ("session_id", "sessionId", "id"))
            if not thread:
                raise MuseProtocolError("thread_create_failed")
        except MuseError as exc:
            # The process exited 0 but gave no usable thread: keep the process facts as closed labels.
            raise _annotate(exc, command="session-start", result=result)
        vm = _find_string(payload, ("vm_id", "vmId"))
        node = _find_string(payload, ("node_id", "nodeId"))
        return MuseSessionStart(thread_id=_bounded_identifier(thread) or "", vm_id=_bounded_identifier(vm), node_id=_bounded_identifier(node))

    async def send(
        self,
        text: str,
        *,
        thread_id: str,
        state_root: Path | str,
        wait_seconds: float = 0.0,
    ) -> MuseSendReceipt:
        argv, root, wait = self.preflight_send(
            text,
            thread_id=thread_id,
            state_root=state_root,
            wait_seconds=wait_seconds,
        )
        result = await self._invoke(
            argv,
            root,
            timeout_seconds=max(30.0, float(wait) + 30.0),
            map_errors=False,
            stderr_prompt=text,
        )
        if result.timed_out or result.returncode not in (0, None):
            raise _error_from_process(result)
        # The provider may emit {"sent": true}; that is retained only as an
        # internal process fact.  It is never surfaced as an ACK/completion.
        if result.stdout.strip():
            try:
                _parse_json_payload(result.stdout, allow_empty=False)
            except MuseError as exc:
                raise _annotate(exc, command="send", result=result) from None
        return MuseSendReceipt(send_attempted=True, acceptance="acceptance_unconfirmed", returncode=result.returncode)

    def preflight_send(
        self,
        text: str,
        *,
        thread_id: str,
        state_root: Path | str,
        wait_seconds: float = 0.0,
    ) -> tuple[list[str], Path, int]:
        """Validate the complete send argv without starting a process.

        The adapter calls this before persisting a turn nonce.  Keeping the
        check side effect free means a local command-line rejection remains a
        retryable ``not_sent`` result after a restart.
        """

        value = str(text)
        thread = _bounded_identifier(thread_id)
        if not thread:
            raise MuseInputError("thread_binding_missing")
        if not value or len(value) > self.max_text_chars:
            raise MuseInputError(MuseErrorCode.INPUT_TOO_LONG if value else MuseErrorCode.INPUT_MISSING)
        if muse_text_wire_bytes(value) > self.max_text_bytes:
            raise MuseInputError(MuseErrorCode.INPUT_TOO_LONG)
        try:
            wait = max(0, min(int(float(wait_seconds)), MAX_WAIT_SECONDS))
        except (TypeError, ValueError):
            raise MuseInputError() from None
        root = _validate_state_root(state_root)
        argv = [self.executable, "send", value, "--thread", thread, "--wait", str(wait)]
        _validate_allowed_argv(argv)
        _validate_argv_length(argv, self.max_argv_chars)
        return argv, root, wait

    async def history(self, *, thread_id: str, state_root: Path | str, timeout_seconds: float = 30.0) -> MuseHistorySnapshot:
        thread = _bounded_identifier(thread_id)
        if not thread:
            raise MuseInputError("thread_binding_missing")
        root = _validate_state_root(state_root)
        # The CLI default (10) can evict the nonce-bearing user message
        # before a long tool turn emits its terminal marker.
        argv = [self.executable, "history", "--thread", thread, *_HISTORY_OPTIONS]
        result = await self._invoke(argv, root, timeout_seconds)
        try:
            payload = _parse_json_payload(result.stdout, allow_empty=False)
            events = _extract_history_events(payload)
        except MuseError as exc:
            raise _annotate(exc, command="history", result=result) from None
        cursor = _find_string(payload, ("cursor", "next_cursor", "nextCursor"))
        return MuseHistorySnapshot(events=tuple(events[:MAX_HISTORY_EVENTS]), cursor=_bounded_identifier(cursor))

    async def health(self, *, state_root: Path | str) -> dict[str, Any]:
        """Return connection/CLI health only; this is not turn completion."""
        try:
            contract = await self.validate_contract(state_root)
        except MuseError as exc:
            return {
                "health": "unavailable",
                "connection": "unavailable",
                "connected": False,
                "contract_validated": False,
                "error_code": exc.code,
                "execution_target": MUSE_EXECUTION_TARGET,
                "local_filesystem": False,
                "sandbox": "remote_uncontrolled",
                "provider": MUSE_PROVIDER,
                "turn_status": "not_evaluated",
            }
        return {
            "health": "healthy",
            "connection": "connected",
            "connected": True,
            "contract_validated": bool(contract.get("help_validated")),
            "version": contract.get("version"),
            "execution_target": MUSE_EXECUTION_TARGET,
            "local_filesystem": False,
            "sandbox": "remote_uncontrolled",
            "provider": MUSE_PROVIDER,
            "turn_status": "not_evaluated",
        }

    async def ensure_vm_awake(self, state_root: Path | str, *, force: bool = False) -> bool:
        root = _validate_state_root(state_root)
        await self._ensure_contract(root)
        key = (_path_key(root), self.executable)
        if not force and key in self._awake_roots and time.monotonic() - self._awake_roots[key] < 60:
            return False
        started = time.monotonic()

        async def probe(command: str, timeout: float = 40.0) -> MuseProcessResult:
            try:
                return await self._invoke([self.executable, command], root, timeout, map_errors=False)
            except MuseError:
                return MuseProcessResult(argv=(self.executable, command), returncode=1)

        result = await probe("status")
        if result.returncode == 0 and not result.timed_out:
            self._awake_roots[key] = time.monotonic()
            return False
        if result.stdout == "auth":
            raise MuseAuthorizationError()
        if result.stdout == "sleeping":
            wake = await probe("wake")
            if wake.stdout == "auth":
                raise MuseAuthorizationError()
            deadline = time.monotonic() + 180
            for _ in range(18):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(10, remaining))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                result = await probe("status", min(40, remaining))
                if result.returncode == 0 and not result.timed_out:
                    self._awake_roots[key] = time.monotonic()
                    logger.info("Muse の VM を起こしました（%d 秒）", round(time.monotonic() - started))
                    return True
                if result.stdout == "auth":
                    raise MuseAuthorizationError()
        logger.warning("Muse の VM が起動しませんでした")
        raise MuseGatewayError(MuseErrorCode.REMOTE_VM_UNAVAILABLE)

    async def _ensure_contract(self, root: Path) -> None:
        if self.verify_contract:
            await self.validate_contract(root)

    async def _invoke(
        self,
        argv: Sequence[str],
        root: Path,
        timeout_seconds: float,
        *,
        map_errors: bool = True,
        stderr_prompt: str | None = None,
    ) -> MuseProcessResult:
        _validate_allowed_argv(argv)
        _validate_argv_length(argv, self.max_argv_chars)
        result = await self._invoke_raw(
            argv,
            root,
            timeout=timeout_seconds,
            stderr_prompt=stderr_prompt,
        )
        if map_errors and result.returncode not in (0, None):
            raise _error_from_process(result)
        return result

    async def _invoke_raw(
        self,
        argv: Sequence[str],
        root: Path,
        *,
        timeout: float,
        stderr_prompt: str | None = None,
    ) -> MuseProcessResult:
        if self.process_runner is _default_process_runner and not _adapter_admitted.get():
            raise RuntimeError("Muse CLI requires adapter admission")
        cli_called = _remote_cli_called.get()
        if cli_called is not None:
            cli_called[0] = True
        environment = _child_environment(root)
        _prove_dedicated_home(root, environment)
        started = time.monotonic()
        command = command_label(argv)
        try:
            runner = self.process_runner if callable(self.process_runner) else getattr(self.process_runner, "run", None)
            if not callable(runner):
                raise MuseProcessError(MuseErrorCode.CLI_UNAVAILABLE)
            value = runner(
                tuple(str(item) for item in argv),
                env=environment,
                cwd=str(root),
                timeout_seconds=max(0.1, float(timeout)),
            )
            if inspect.isawaitable(value):
                value = await value
        except FileNotFoundError:
            raise _annotate(MuseProcessError(MuseErrorCode.CLI_UNAVAILABLE), command=command, started=started, cause_type="FileNotFoundError") from None
        except (asyncio.TimeoutError, TimeoutError):
            raise _annotate(MuseTimeoutError(), command=command, started=started, cause_type="TimeoutError") from None
        except MuseError as exc:
            raise _annotate(exc, command=command, started=started)
        except Exception as exc:
            raise _annotate(
                MuseProcessError(MuseErrorCode.CLI_UNAVAILABLE), command=command, started=started,
                cause_type=closed_exception_type(type(exc).__name__),
            ) from None
        if len(argv) == 2 and argv[1] in {"status", "wake"}:
            # Never retain probe output or its diagnostics: it can contain VM credentials.
            if isinstance(value, MuseProcessResult):
                output = value.stdout + "\n" + value.stderr
                code, timed_out = value.returncode, value.timed_out
            elif isinstance(value, Mapping):
                output = str(value.get("stdout") or "") + "\n" + str(value.get("stderr") or "")
                code, timed_out = _int_or_none(value.get("returncode")), value.get("timed_out") is True
            else:
                raise MuseProcessError()
            return MuseProcessResult(argv=tuple(argv), returncode=code, timed_out=timed_out,
                                     stdout=_vm_probe_signal(output, code))
        if isinstance(value, MuseProcessResult):
            diagnostics = value.diagnostics
            if diagnostics is None:
                diagnostics = classify_cli_stderr(value.stderr, timed_out=value.timed_out)
            # Scrub before dropping the process text, even for runners that supplied
            # their own closed-vocabulary classifier result.
            stderr_evidence = sanitize_stderr_tail(value.stderr, prompt=stderr_prompt)
            return replace(
                value,
                stderr="",
                diagnostics=diagnostics,
                stderr_evidence=stderr_evidence,
            )
        if isinstance(value, Mapping):
            timed_out = value.get("timed_out") is True
            raw_stderr = str(value.get("stderr") or "")
            return MuseProcessResult(
                argv=tuple(str(item) for item in argv),
                returncode=_int_or_none(value.get("returncode")),
                stdout=str(value.get("stdout") or ""),
                stderr="",  # stderr is never retained in public evidence.
                timed_out=timed_out,
                duration_ms=max(0, int((time.monotonic() - started) * 1000)),
                diagnostics=classify_cli_stderr(raw_stderr, timed_out=timed_out),
                stderr_evidence=sanitize_stderr_tail(raw_stderr, prompt=stderr_prompt),
            )
        raise MuseProcessError()


def _admitted_muse_method(kind: str):
    def decorate(method):
        @wraps(method)
        async def wrapped(self, *args, **kwargs):
            admitted_event = kwargs.pop("_admitted_event", None)
            on_admitted = kwargs.pop("_on_admitted", None)
            after_refresh = kwargs.pop("_after_auth_refresh", False)
            claim = args[0] if args else kwargs.get("claim")
            admission_kwargs = self._admission_identity(claim) if claim is not None and kind != "mapping" else {}
            import inspect
            try:
                inspect.signature(self.admission).bind(**admission_kwargs)
            except (TypeError, ValueError):
                admission_kwargs = {}
            if admission_kwargs and after_refresh and method.__name__ == "execute":
                admission_kwargs["after_auth_refresh"] = True
            async with self.admission(**admission_kwargs) as section:
                if admitted_event is not None:
                    admitted_event.set()
                if on_admitted is not None:
                    await on_admitted()
                from .muse_remote_session_store import muse_target_is_current
                if kind != "mapping" and not muse_target_is_current(
                    self.target_resolver or self.credential_resolver
                ):
                    if getattr(section, "adopted", False):
                        section.mark_uncertain()
                    if kind == "ack":
                        return False
                    return self._outcome(
                        "blocked", "muse_target_stale", turn_status="not_sent",
                        send_attempted=False, safe_to_send=False, acceptance="not_attempted",
                    )
                if getattr(section, "adopted", False) and admission_kwargs:
                    try:
                        binding = await self._get_binding(self._binding_key(claim))
                        nonce = binding.current_turn_nonce if binding else None
                        if nonce:
                            await section.checkpoint({**admission_kwargs["correlation"], "nonce": hashlib.sha256(nonce.encode()).hexdigest()})
                    except MuseError:
                        section.mark_uncertain()
                        raise
                token = _adapter_admitted.set(True)
                cli_called = [False]
                cli_token = _remote_cli_called.set(cli_called)
                admitted_correlation = (
                    admission_kwargs.get("correlation")
                    if isinstance(admission_kwargs, Mapping)
                    else None
                )
                section_token = (
                    _admitted_section.set((section, admitted_correlation))
                    if hasattr(section, "checkpoint") and isinstance(admitted_correlation, Mapping)
                    else None
                )
                try:
                    if getattr(section, "adopted", False) and method.__name__ == "send_pinned_turn":
                        section.mark_uncertain()
                        return self._outcome("uncertain", MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
                            turn_status="uncertain", send_attempted=True, safe_to_send=False,
                            acceptance="acceptance_unconfirmed", history_reconciled=False)
                    if getattr(section, "adopted", False) and method.__name__ == "execute":
                        authority = kwargs.get("current_authority", kwargs.get("current_agent_authority", kwargs.get("authority", kwargs.get("run"))))
                        outcome = await type(self).reconcile.__wrapped__(
                            self,
                            claim,
                            current_authority=authority,
                            completion_marker=kwargs.get("completion_marker"),
                        )
                    else:
                        outcome = await method(self, *args, **kwargs)
                    if kind == "outcome" and hasattr(section, "mark_uncertain"):
                        result = outcome.result if isinstance(outcome.result, Mapping) else {}
                        metadata = outcome.metadata if isinstance(outcome.metadata, Mapping) else {}
                        unsent = result.get("send_attempted") is False and result.get("acceptance") == "not_attempted" and result.get("turn_status") == "not_sent"
                        no_remote_call = result.get("send_attempted") is False and not cli_called[0]
                        confirmed = outcome.classification == "succeeded" and (metadata.get("history_reconciled") is True or result.get("acceptance") == "acceptance_confirmed")
                        if not (confirmed or ((unsent or no_remote_call) and not getattr(section, "adopted", False))):
                            section.mark_uncertain()
                            if admission_kwargs and hasattr(section, "checkpoint"):
                                try:
                                    binding = await self._get_binding(self._binding_key(claim))
                                    nonce = binding.current_turn_nonce if binding else None
                                    if nonce:
                                        await section.checkpoint({**admission_kwargs["correlation"], "nonce": hashlib.sha256(nonce.encode()).hexdigest()})
                                except (MuseError, ValueError):
                                    pass
                    elif kind == "ack" and hasattr(section, "mark_uncertain") and not outcome:
                        section.mark_uncertain()
                    return outcome
                finally:
                    if section_token is not None:
                        _admitted_section.reset(section_token)
                    _remote_cli_called.reset(cli_token)
                    _adapter_admitted.reset(token)
        return wrapped
    return decorate


class MuseRemoteExecutionAdapter:
    """One remote Muse turn for the common AgentWork coordinator."""

    name = MUSE_ADAPTER_KEY
    adapter_key = MUSE_ADAPTER_KEY
    execution_adapter = MUSE_ADAPTER_KEY
    descriptor = MUSE_PROVIDER_DESCRIPTOR
    required_capabilities = (REMOTE_AGENT_DELEGATE,)
    capabilities = frozenset({REMOTE_AGENT_DELEGATE})

    def __init__(
        self,
        *,
        client: MuseRemoteClient | None = None,
        admission: Callable[[], Any] | None = None,
        credential_resolver: CredentialResolver | Any | None = None,
        state_root_resolver: StateRootResolver | Any | None = None,
        target_resolver: CredentialResolver | Any | None = None,
        binding_store: MuseBindingStore | Any | None = None,
        privacy_gateway: Any | None = None,
        egress_gateway: Any | None = None,
        egress_gate: Any | None = None,
        wait_seconds: float = 0.0,
        reconcile_timeout_seconds: float = 0.0,
        poll_interval_seconds: float = 0.0,
    ) -> None:
        self.admission = admission if admission is not None else lambda **kw: muse_section(maintenance=False, **kw)
        self.client = client or MuseRemoteClient()
        self.credential_resolver = credential_resolver
        self.state_root_resolver = state_root_resolver
        self.target_resolver = target_resolver
        self.binding_store = binding_store
        self.privacy_gateway = privacy_gateway if privacy_gateway is not None else egress_gateway if egress_gateway is not None else egress_gate
        self.wait_seconds = max(0.0, min(float(wait_seconds), MAX_WAIT_SECONDS))
        self.reconcile_timeout_seconds = max(0.0, min(float(reconcile_timeout_seconds), 600.0))
        self.poll_interval_seconds = max(0.0, min(float(poll_interval_seconds), 60.0))
        self._active: dict[str, _TurnRuntime] = {}
        self._unsafe_keys: set[str] = set()
        self._settled: dict[str, ExecutionOutcome] = {}
        self._work_binding_keys: dict[str, str] = {}

    def _admission_identity(self, claim: Any) -> dict[str, Any]:
        from .shared_resources.boundary import _context
        import json
        context = _context.get()
        if context is None or "job_id" not in context[0]:
            return {}
        values = context[0]
        identity = {key: values.get(key) for key in ("owner_user_id", "job_id", "step_id", "plan_generation")}
        identity["binding"] = self._binding_key(claim)
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        channel = hashlib.sha256(identity["binding"].encode()).hexdigest()
        return {"operation_id": "muse:" + digest, "correlation": {"identity": digest, "channel": channel}}

    def required_capabilities(self, claim: Any) -> tuple[str, ...]:
        del claim
        return (REMOTE_AGENT_DELEGATE,)

    def supports(self, claim: Any) -> bool:
        return str(_claim_value(claim, "execution_adapter", "") or "") == self.adapter_key

    def execution_manifest(self, claim: Any, **_: Any) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "provider": MUSE_PROVIDER,
            "adapter_key": MUSE_ADAPTER_KEY,
            "execution_target": MUSE_EXECUTION_TARGET,
            "capabilities": [REMOTE_AGENT_DELEGATE],
            "local_filesystem": False,
            "sandbox": "remote_uncontrolled",
            "model": None,
            "effort": None,
        }

    @_admitted_muse_method("outcome")
    async def execute(
        self,
        claim: Any,
        *,
        coordinator: Any | None = None,
        session: Any | None = None,
        run_id: str | None = None,
        run: Any | None = None,
        authority: Any | None = None,
        current_authority: Any | None = None,
        current_agent_authority: Any | None = None,
        completion_marker: str | None = None,
        **_: Any,
    ) -> ExecutionOutcome:
        del coordinator, session, run_id
        work_id = _bounded_identifier(_claim_value(claim, "work_item_id", "")) or uuid.uuid4().hex
        current_authority = current_authority if current_authority is not None else current_agent_authority if current_agent_authority is not None else authority if authority is not None else run
        runtime = _TurnRuntime(binding_key=self._binding_key(claim))
        if work_id in self._active or self._work_binding_keys.get(work_id, runtime.binding_key) != runtime.binding_key:
            return self._outcome("blocked", MuseErrorCode.THREAD_BINDING_UNSAFE, turn_status="blocked",
                                 send_attempted=None, safe_to_send=False, acceptance="acceptance_unconfirmed")
        self._work_binding_keys[work_id] = runtime.binding_key
        runtime.task = asyncio.current_task()
        self._active[work_id] = runtime
        try:
            outcome = await self._execute_one(
                claim,
                runtime,
                authority=current_authority,
                completion_marker=completion_marker,
            )
            if outcome.classification == "succeeded":
                self._settled[work_id] = outcome
            return outcome
        except asyncio.CancelledError:
            if not runtime.suspended:
                await self._mark_unsafe(runtime.binding_key, reason=MuseErrorCode.SEND_CANCELLED_LOCAL)
            return self._outcome(
                "cancelled",
                "send_suspended" if runtime.suspended else MuseErrorCode.SEND_CANCELLED_LOCAL,
                turn_status="local_stopped",
                send_attempted=runtime.process_started,
                safe_to_send=False,
                acceptance="acceptance_unconfirmed",
            )
        finally:
            self._active.pop(work_id, None)

    async def cancel(self, work_item_id: str) -> Mapping[str, Any]:
        """Stop local polling/process work; Muse remote cancellation is unsupported."""

        key = _bounded_identifier(work_item_id) or ""
        runtime = self._active.get(key)
        if runtime is not None:
            runtime.cancel_event.set()
            current = asyncio.current_task()
            if runtime.task is not None and runtime.task is not current and not runtime.task.done():
                runtime.task.cancel()
                # Let the owning turn persist its cancellation fence and release
                # admission; never wait indefinitely for a stuck provider.
                await asyncio.wait({runtime.task}, timeout=1.0)
        binding_key = await self._cancel_binding_key(key, runtime)
        admission_kwargs = self._admission_identity({"work_item_id": key, "metadata": {"remote_target_key": binding_key}})
        if admission_kwargs and runtime is None and key not in self._work_binding_keys:
            from .shared_resources.muse import pending_job_admission
            admission_kwargs = await pending_job_admission() or admission_kwargs
        import inspect
        try:
            inspect.signature(self.admission).bind(**admission_kwargs)
        except (TypeError, ValueError):
            admission_kwargs = {}
        async with self.admission(**admission_kwargs) as section:
            if getattr(section, "adopted", False):
                section.mark_uncertain()
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.SEND_CANCELLED_LOCAL)
            return {
                "status": "local_stopped",
                "remote_status": "remote_unconfirmed",
                "safe_to_send": False,
                "remote_cancel_called": False,
                "execution_target": MUSE_EXECUTION_TARGET,
                "local_filesystem": False,
                "sandbox": "remote_uncontrolled",
            }

    async def suspend(self, work_item_id: str) -> Mapping[str, Any]:
        key = _bounded_identifier(work_item_id) or ""
        runtime = self._active.get(key)
        if runtime is not None:
            runtime.suspended = True
            runtime.cancel_event.set()
            if runtime.task is not None and runtime.task is not asyncio.current_task() and not runtime.task.done():
                runtime.task.cancel()
                await asyncio.wait({runtime.task}, timeout=1.0)
        return {"status": "local_suspended", "safe_to_send": False}

    def begin_tool_loop(self, claim: Any) -> _TurnRuntime:
        """Register one cancellable owner-bound loop across all its rounds."""

        work_id = _bounded_identifier(_claim_value(claim, "work_item_id", ""))
        if not work_id:
            raise MuseBindingError(MuseErrorCode.THREAD_BINDING_MISMATCH)
        if work_id in self._active:
            raise MuseBindingError(MuseErrorCode.THREAD_BINDING_UNSAFE)
        runtime = _TurnRuntime(binding_key=self._binding_key(claim))
        runtime.task = asyncio.current_task()
        self._active[work_id] = runtime
        self._work_binding_keys[work_id] = runtime.binding_key
        return runtime

    def end_tool_loop(self, claim: Any, runtime: _TurnRuntime) -> None:
        """Release the in-process cancellation handle after the loop settles."""

        work_id = _bounded_identifier(_claim_value(claim, "work_item_id", ""))
        if work_id and self._active.get(work_id) is runtime:
            self._active.pop(work_id, None)

    @staticmethod
    def tool_loop_should_cancel(runtime: _TurnRuntime) -> bool:
        return runtime.cancel_event.is_set()

    @_admitted_muse_method("outcome")
    async def execute_tool_loop_round(
        self,
        claim: Any,
        *,
        runtime: _TurnRuntime,
        prompt: str,
        turn_nonce: str,
        authority: Any | None = None,
        send_ordinal: int = 1,
    ) -> ExecutionOutcome:
        """Send one coordinator-owned nonce, preserving its binding on success.

        The caller must durably journal ``turn_nonce`` before invoking this
        method. An existing nonce with another value is never overwritten or
        replayed; only the same nonce may enter the existing history-only
        recovery path.
        """

        work_id = _bounded_identifier(_claim_value(claim, "work_item_id", ""))
        nonce = _bounded_identifier(turn_nonce)
        if (
            not work_id
            or not nonce
            or self._active.get(work_id) is not runtime
            or runtime.binding_key != self._binding_key(claim)
            or not isinstance(prompt, str)
            or not prompt
            or type(send_ordinal) is not int
            or not 1 <= send_ordinal <= 10_000
        ):
            return self._outcome(
                "blocked",
                MuseErrorCode.THREAD_BINDING_UNSAFE,
                turn_status="not_sent",
                send_attempted=False,
                safe_to_send=False,
                acceptance="not_attempted",
            )
        try:
            binding = await self._get_binding(runtime.binding_key)
        except MuseError as exc:
            return self._outcome(
                "blocked",
                exc.code,
                turn_status="not_sent",
                send_attempted=False,
                safe_to_send=False,
                acceptance="not_attempted",
            )
        if binding is not None and binding.current_turn_nonce:
            if (
                binding.current_turn_nonce != nonce
                or not _binding_run_matches(binding, claim)
            ):
                return self._outcome(
                    "uncertain",
                    MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
                    turn_status="uncertain",
                    send_attempted=_attempted_for_recovery(binding),
                    safe_to_send=False,
                    acceptance="acceptance_unconfirmed",
                    role_delivery=_role_receipt(binding),
                    history_reconciled=False,
                    reconciliation_diagnostic="tool_loop_nonce_mismatch",
                )
        elif binding is not None and binding.last_acknowledged_nonce_hash:
            # A new durable round supersedes the in-memory acknowledgement
            # receipt from the just-settled round. Local dispatch still checks
            # the live nonce in the binding before using this map.
            stale = [
                item
                for item in runtime.confirmed_turns
                if hashlib.sha256(item.encode("utf-8")).hexdigest()
                == binding.last_acknowledged_nonce_hash
            ]
            for item in stale:
                runtime.confirmed_turns.pop(item, None)
        elif binding is not None and binding.current_run_id:
            return self._outcome(
                "blocked",
                MuseErrorCode.THREAD_BINDING_UNSAFE,
                turn_status="blocked",
                send_attempted=False,
                safe_to_send=False,
                acceptance="not_attempted",
                role_delivery=_role_receipt(binding),
            )
        outcome = await self._execute_one(
            claim,
            runtime,
            authority=authority,
            prompt_override=prompt,
            turn_nonce_override=nonce,
            preserve_binding_on_completion=True,
            send_ordinal=send_ordinal,
        )
        outcome = self._annotate_tool_loop_nonce(outcome, nonce)
        self._remember_confirmed_turn(runtime, nonce, outcome)
        return outcome

    @_admitted_muse_method("outcome")
    async def reconcile_tool_loop_round(
        self,
        claim: Any,
        *,
        runtime: _TurnRuntime,
        turn_nonce: str,
        authority: Any | None = None,
    ) -> ExecutionOutcome:
        """Read history for one exact pending loop nonce; never sends."""

        nonce = _bounded_identifier(turn_nonce)
        if not nonce or runtime.binding_key != self._binding_key(claim):
            return self._outcome(
                "blocked",
                MuseErrorCode.THREAD_BINDING_MISMATCH,
                turn_status="uncertain",
                send_attempted=False,
                safe_to_send=False,
                acceptance="acceptance_unconfirmed",
                history_reconciled=False,
                reconciliation_diagnostic="binding_mismatch",
            )
        binding = await self._get_binding(runtime.binding_key)
        if (
            binding is None
            or binding.current_turn_nonce != nonce
            or not _binding_run_matches(binding, claim)
        ):
            return self._outcome(
                "uncertain",
                MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
                turn_status="uncertain",
                send_attempted=_attempted_for_recovery(binding) if binding else None,
                safe_to_send=False,
                acceptance="acceptance_unconfirmed",
                history_reconciled=False,
                reconciliation_diagnostic="pending_nonce_unavailable",
            )
        outcome = await self.reconcile(
            claim,
            authority=authority,
            preserve_binding=True,
            expected_turn_nonce=nonce,
        )
        outcome = self._annotate_tool_loop_nonce(outcome, nonce)
        self._remember_confirmed_turn(runtime, nonce, outcome)
        return outcome

    @_admitted_muse_method("ack")
    async def acknowledge_tool_loop_round(
        self,
        claim: Any,
        *,
        runtime: _TurnRuntime,
        turn_nonce: str,
        authority: Any | None = None,
    ) -> bool:
        """Clear one already-correlated nonce after coordinator state is durable."""

        nonce = _bounded_identifier(turn_nonce)
        run_id = _claim_run_id(claim)
        if (
            not nonce
            or not run_id
            or runtime.binding_key != self._binding_key(claim)
        ):
            return False
        validation = self._validate_claim(claim, authority=authority)
        if validation is not None:
            return False
        try:
            context = await self._resolve_context(claim, authority=authority)
            binding = await self._get_binding(runtime.binding_key)
        except Exception:
            return False
        if binding is None:
            return False
        if (
            binding.owner_id != context.owner_id
            or binding.agent_id != context.agent_id
            or binding.revision_id != context.revision_id
            or binding.remote_target_key != context.remote_target_key
            or str(binding.unsafe_reason or "") == MuseErrorCode.SEND_CANCELLED_LOCAL
        ):
            return False
        nonce_hash = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
        if binding.current_turn_nonce is None:
            return bool(
                binding.safe_to_send
                and binding.state == "bound"
                and binding.last_acknowledged_nonce_hash == nonce_hash
                and binding.last_acknowledged_run_id == run_id
            )
        if (
            runtime.confirmed_turns.get(nonce) is None
            or
            binding.current_turn_nonce != nonce
            or binding.current_run_id != run_id
            or binding.state not in {_TURN_ATTEMPTED, "unsafe"}
        ):
            return False
        acknowledged = replace(
            binding,
            current_turn_nonce=None,
            current_run_id=None,
            previous_turn_nonces=(),
            turn_count=binding.turn_count + 1,
            safe_to_send=True,
            state="bound",
            unsafe_reason=None,
            unsafe_cause=None,
            last_acknowledged_nonce_hash=nonce_hash,
            last_acknowledged_run_id=run_id,
        ).normalized()
        try:
            await self._persist_binding(runtime.binding_key, acknowledged)
        except Exception:
            self._unsafe_keys.add(runtime.binding_key)
            return False
        self._unsafe_keys.discard(runtime.binding_key)
        return True

    @staticmethod
    def _annotate_tool_loop_nonce(outcome: ExecutionOutcome, nonce: str) -> ExecutionOutcome:
        if outcome.classification != "succeeded":
            return outcome
        metadata = dict(outcome.metadata or {})
        metadata["tool_loop_turn_nonce_sha256"] = hashlib.sha256(
            nonce.encode("utf-8")
        ).hexdigest()
        return replace(outcome, metadata=metadata)

    @staticmethod
    def _remember_confirmed_turn(
        runtime: _TurnRuntime,
        nonce: str,
        outcome: ExecutionOutcome,
    ) -> None:
        result = outcome.result if isinstance(outcome.result, Mapping) else {}
        metadata = outcome.metadata if isinstance(outcome.metadata, Mapping) else {}
        if (
            outcome.classification == "succeeded"
            and str(metadata.get("turn_status") or "") == "confirmed"
            and result.get("assistant_artifact_complete") is True
            and not result.get("assistant_text_truncated")
            and isinstance(result.get("assistant_message_id"), str)
            and isinstance(result.get("assistant_text"), str)
        ):
            runtime.confirmed_turns[nonce] = (
                str(result["assistant_message_id"]),
                hashlib.sha256(str(result["assistant_text"]).encode("utf-8")).hexdigest(),
            )

    async def _cancel_binding_key(self, work_item_id: str, runtime: _TurnRuntime | None) -> str:
        """Resolve the binding currently owned by a work item before poisoning it."""

        if runtime is not None:
            return runtime.binding_key
        mapped = self._work_binding_keys.get(work_item_id)
        if mapped:
            return mapped
        # Durable integrations may expose a work-item lookup even after this
        # adapter instance lost its in-memory runtime.  Probe only optional
        # read ports; cancellation never creates, sends, or deletes a remote
        # session.
        store = self.binding_store
        if store is not None:
            for name in (
                "get_active_binding_key",
                "get_binding_key_for_work_item",
                "find_active_binding",
                "lookup_active_binding",
            ):
                callback = getattr(store, name, None)
                if not callable(callback):
                    continue
                try:
                    value = await _call_port(callback, work_item_id=work_item_id, binding_key=work_item_id, key=work_item_id)
                except Exception:
                    continue
                if isinstance(value, str):
                    candidate = _bounded_identifier(value)
                    if candidate:
                        return candidate
                if isinstance(value, Mapping):
                    for field_name in ("binding_key", "remote_target_key", "thread_binding_key", "key"):
                        candidate = _bounded_identifier(value.get(field_name))
                        if candidate:
                            return candidate
        return work_item_id

    @_admitted_muse_method("mapping")
    async def dispose_thread(self, binding_key: str) -> Mapping[str, Any]:
        """Explicitly forget a poisoned binding; this never deletes a remote session."""

        key = _bounded_identifier(binding_key) or ""
        self._unsafe_keys.discard(key)
        for work_id, work_binding_key in tuple(self._work_binding_keys.items()):
            if work_binding_key == key:
                self._settled.pop(work_id, None)
                self._work_binding_keys.pop(work_id, None)
        if self.binding_store is not None:
            await _store_call(self.binding_store, ("dispose",), key)
        return {
            "status": "disposed_local_binding",
            "remote_session_deleted": False,
            "safe_to_send": False,
            "execution_target": MUSE_EXECUTION_TARGET,
            "local_filesystem": False,
            "sandbox": "remote_uncontrolled",
        }

    @_admitted_muse_method("outcome")
    async def follow_up(self, claim: Any, *, current_authority: Any | None = None, text: str) -> ExecutionOutcome:
        validation = self._validate_claim(claim, authority=current_authority)
        if validation is not None:
            return validation
        role = self._role_context(_claim_metadata(claim))
        try:
            context = await self._resolve_context(claim, authority=current_authority)
            binding_key = self._binding_key(claim)
            binding = await self._get_binding(binding_key)
        except MuseError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if (binding is None or not binding.current_turn_nonce
                or binding.state not in {_TURN_ATTEMPTED, "unsafe"}
                or _binding_blocks_recovery(binding, claim)
                or _binding_mismatch(binding, context, role)):
            return self._outcome("blocked", MuseErrorCode.THREAD_BINDING_UNSAFE, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted", reconciliation_diagnostic="follow_up_ineligible")
        nonce = str(uuid.uuid4())
        previous_nonce_for_text = binding.previous_turn_nonces[0] if binding.previous_turn_nonces else binding.current_turn_nonce
        prior_nonces = tuple(
            dict.fromkeys(
                [item for item in (*binding.previous_turn_nonces, binding.current_turn_nonce) if item]
            )
        )
        try:
            body = _compose_turn_text(text.replace("{previous_nonce}", previous_nonce_for_text), nonce=nonce, role=role, first_turn=False)
            body = await self._protect_outbound(body, nonce=nonce)
            self._preflight_send(body, thread_id=binding.thread_id, state_root=context.state_root, wait_seconds=0)
            binding = replace(
                binding,
                current_turn_nonce=nonce,
                previous_turn_nonces=prior_nonces,
                state=_TURN_PINNED,
                safe_to_send=False,
                unsafe_reason=None,
                unsafe_cause=None,
            )
            await self._persist_binding(binding_key, binding)
            active_section = _admitted_section.get()
            if active_section is not None:
                section, base_correlation = active_section
                checkpoint_fn = getattr(section, "checkpoint", None)
                if callable(checkpoint_fn):
                    checkpoint_payload = {
                        **base_correlation,
                        "nonce": hashlib.sha256(nonce.encode("utf-8")).hexdigest(),
                    }
                    try:
                        params = inspect.signature(checkpoint_fn).parameters
                    except (TypeError, ValueError):
                        params = {}
                    if "allow_nonce_update" in params or any(
                        param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
                    ):
                        await checkpoint_fn(checkpoint_payload, allow_nonce_update=True)
                    else:
                        await checkpoint_fn(checkpoint_payload)
        except MuseInputError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
        except MuseError as exc:
            if exc.code in {MuseErrorCode.OUTBOUND_GATE_REQUIRED, MuseErrorCode.OUTBOUND_GATE_DENIED}:
                return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
            self._unsafe_keys.add(binding_key)
            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed")
        except Exception:
            self._unsafe_keys.add(binding_key)
            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed")
        try:
            attempted_binding = replace(binding, state=_TURN_ATTEMPTED, safe_to_send=False)
            await self._persist_binding(binding_key, attempted_binding)
            binding = attempted_binding
        except Exception:
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.BINDING_PERSIST_FAILED)
            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding))
        try:
            await self.client.send(body, thread_id=binding.thread_id, state_root=context.state_root, wait_seconds=0)
        except MuseError as exc:
            cause = _cause_from_exception(exc)
            diagnostic = _cli_failure_diagnostic_from_exception(exc, send_ordinal=1)
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=exc.code, cause=cause)
            return self._outcome("blocked" if isinstance(exc, MuseAuthorizationError) else "uncertain", exc.code, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause, cli_failure_diagnostic=diagnostic)
        except Exception as exc:
            cause = _cause_from_exception(exc)
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.SEND_ACCEPTANCE_UNCONFIRMED, cause=cause)
            return self._outcome("uncertain", MuseErrorCode.SEND_ACCEPTANCE_UNCONFIRMED, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause)
        return self._outcome("uncertain", MuseErrorCode.SEND_RESPONSE_UNCORRELATED, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding), history_reconciled=False, reconciliation_diagnostic="follow_up_sent")

    @_admitted_muse_method("outcome")
    async def send_pinned_turn(self, claim: Any, *, current_authority: Any | None = None) -> ExecutionOutcome:
        """Only a durable pre-send pin permits dispatch. Missing history never proves non-delivery."""
        validation = self._validate_claim(claim, authority=current_authority)
        if validation is not None:
            return validation
        role = self._role_context(_claim_metadata(claim))
        try:
            context = await self._resolve_context(claim, authority=current_authority)
            binding_key = self._binding_key(claim)
            binding = await self._get_binding(binding_key)
        except MuseError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if (binding is None or not binding.current_turn_nonce
                or binding.previous_turn_nonces
                or binding.state != _TURN_PINNED
                or _binding_blocks_recovery(binding, claim) or _binding_mismatch(binding, context, role)
                or binding.thread_id.startswith(_PENDING_THREAD_PREFIX)):
            return self._outcome("blocked", MuseErrorCode.THREAD_BINDING_UNSAFE, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted", reconciliation_diagnostic="pinned_send_ineligible")
        try:
            history = await self.client.history(thread_id=binding.thread_id, state_root=context.state_root)
        except MuseError as exc:
            return self._outcome("uncertain", exc.code, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", history_reconciled=False, reconciliation_diagnostic="history_unavailable")
        if any(_user_turn_matches(event, binding.current_turn_nonce) for event in history.events):
            return await self._reconcile_binding(claim, binding_key=binding_key, binding=binding, context=context)
        try:
            body = _compose_turn_text(_input_text(_claim_metadata(claim)), nonce=binding.current_turn_nonce, role=role, first_turn=binding.turn_count == 0)
            body = await self._protect_outbound(body, nonce=binding.current_turn_nonce, claim=claim)
            self._preflight_send(body, thread_id=binding.thread_id, state_root=context.state_root, wait_seconds=0)
        except MuseInputError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
        except MuseError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
        try:
            binding = replace(binding, state=_TURN_ATTEMPTED, safe_to_send=False, unsafe_reason=None, unsafe_cause=None)
            await self._persist_binding(binding_key, binding)
        except Exception:
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.BINDING_PERSIST_FAILED)
            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding))
        try:
            await self.client.send(body, thread_id=binding.thread_id, state_root=context.state_root, wait_seconds=0)
        except MuseError as exc:
            cause = _cause_from_exception(exc)
            diagnostic = _cli_failure_diagnostic_from_exception(exc, send_ordinal=1)
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=exc.code, cause=cause)
            return self._outcome("blocked" if isinstance(exc, MuseAuthorizationError) else "uncertain", exc.code, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause, cli_failure_diagnostic=diagnostic)
        except Exception as exc:
            cause = _cause_from_exception(exc)
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.SEND_ACCEPTANCE_UNCONFIRMED, cause=cause)
            return self._outcome("uncertain", MuseErrorCode.SEND_ACCEPTANCE_UNCONFIRMED, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause)
        return self._outcome("uncertain", MuseErrorCode.SEND_RESPONSE_UNCORRELATED, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding), history_reconciled=False, reconciliation_diagnostic="pinned_turn_sent")

    @_admitted_muse_method("outcome")
    async def reconcile(
        self,
        claim: Any,
        *,
        authority: Any | None = None,
        current_authority: Any | None = None,
        current_agent_authority: Any | None = None,
        run: Any | None = None,
        preserve_binding: bool = False,
        expected_turn_nonce: str | None = None,
        completion_marker: str | None = None,
        accept_without_marker: bool = False,
        expected_unmarked_text: str | None = None,
    ) -> ExecutionOutcome:
        """Read-only recovery for an existing nonce; never resends.

        Identity and authority are revalidated before the thread history is
        opened.  This ordering prevents a stale credential or revoked agent
        run from reading an old remote conversation.
        """

        current_authority = current_authority if current_authority is not None else current_agent_authority if current_agent_authority is not None else authority if authority is not None else run
        binding_key = self._binding_key(claim)
        try:
            validation = self._validate_claim(claim, authority=current_authority)
            if validation is not None:
                validation.metadata = {
                    **dict(validation.metadata or {}),
                    "history_reconciled": False,
                    "reconciliation_diagnostic": "binding_mismatch",
                }
                return validation
            role = self._role_context(_claim_metadata(claim))
            context = await self._resolve_context(claim, authority=current_authority)
            binding = await self._get_binding(binding_key)
            if binding is None or not binding.current_turn_nonce:
                # No nonce means there is nothing to correlate.  Do not guess that a send happened:
                # report only what the durable record proves (False / True / unknown).
                attempted = _binding_send_attempted(binding)
                return self._outcome(
                    "uncertain",
                    MuseErrorCode.THREAD_CREATE_UNCERTAIN if attempted is False else MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
                    turn_status="uncertain",
                    send_attempted=attempted,
                    safe_to_send=False,
                    acceptance="acceptance_unconfirmed",
                    history_reconciled=False,
                    reconciliation_diagnostic="no_pending_nonce",
                )
            if (
                expected_turn_nonce is not None
                and binding.current_turn_nonce != _bounded_identifier(expected_turn_nonce)
            ):
                return self._outcome(
                    "uncertain",
                    MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
                    turn_status="uncertain",
                    send_attempted=_attempted_for_recovery(binding),
                    safe_to_send=False,
                    acceptance="acceptance_unconfirmed",
                    history_reconciled=False,
                    reconciliation_diagnostic="tool_loop_nonce_mismatch",
                )
            mismatch = _binding_mismatch(binding, context, role)
            if mismatch:
                return self._outcome(
                    "blocked",
                    mismatch,
                    turn_status="uncertain",
                    send_attempted=binding.state == _TURN_ATTEMPTED or binding.state == "unsafe",
                    safe_to_send=False,
                    acceptance="acceptance_unconfirmed",
                    role_delivery=_role_receipt(binding),
                    history_reconciled=False,
                    reconciliation_diagnostic="binding_mismatch",
                )
            return await self._reconcile_binding(
                claim,
                binding_key=binding_key,
                binding=binding,
                context=context,
                preserve_binding=preserve_binding,
                completion_marker=completion_marker,
                accept_without_marker=accept_without_marker,
                expected_unmarked_text=expected_unmarked_text,
            )
        except MuseError as exc:
            attempted: bool | None = False
            try:
                binding = await self._get_binding(binding_key)
                if binding is not None:
                    attempted = _attempted_for_recovery(binding)
            except Exception:
                pass
            classification = (
                "blocked"
                if exc.code
                in {
                    MuseErrorCode.CREDENTIAL_UNAVAILABLE,
                    MuseErrorCode.REMOTE_TARGET_DISABLED,
                    MuseErrorCode.REMOTE_AUTHENTICATION_FAILED,
                    MuseErrorCode.REMOTE_VM_UNBOUND,
                    MuseErrorCode.CURRENT_AUTH_MISMATCH,
                    MuseErrorCode.THREAD_BINDING_MISMATCH,
                    MuseErrorCode.ROLE_REVISION_MISMATCH,
                    MuseErrorCode.REMOTE_CAPABILITY_REQUIRED,
                    MuseErrorCode.REMOTE_LOCAL_CAPABILITY,
                }
                else "uncertain"
            )
            return self._outcome(
                classification,
                exc.code,
                turn_status="not_sent" if attempted is False else "uncertain",
                send_attempted=attempted,
                safe_to_send=attempted is False,
                acceptance="acceptance_unconfirmed",
                history_reconciled=False,
                reconciliation_diagnostic="authority_unavailable",
            )
        except Exception:
            return self._outcome(
                "uncertain",
                MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
                turn_status="uncertain",
                send_attempted=True,
                safe_to_send=False,
                acceptance="acceptance_unconfirmed",
                history_reconciled=False,
                reconciliation_diagnostic="history_unavailable",
            )

    async def _recover_sleeping_vm(self, context: MuseCredentialResolution) -> bool:
        """Wake only while recovering an unconfirmed turn, never to admit a send."""
        ensure_awake = getattr(self.client, "ensure_vm_awake", None)
        if not callable(ensure_awake):
            return False
        try:
            return bool(await ensure_awake(context.state_root))
        except MuseError:
            return False

    async def _reconcile_binding(
        self,
        claim: Any,
        *,
        binding_key: str,
        binding: MuseBinding,
        context: MuseCredentialResolution,
        preserve_binding: bool = False,
        completion_marker: str | None = None,
        accept_without_marker: bool = False,
        expected_unmarked_text: str | None = None,
    ) -> ExecutionOutcome:
        """Reconcile one persisted nonce using history only."""

        attempted = binding.state in {_TURN_ATTEMPTED, "unsafe"}
        if binding.state == _THREAD_CREATE_PENDING:
            return self._outcome(
                "uncertain",
                MuseErrorCode.THREAD_CREATE_UNCERTAIN,
                turn_status="uncertain",
                send_attempted=False,
                safe_to_send=False,
                acceptance="acceptance_unconfirmed",
                history_reconciled=False,
                reconciliation_diagnostic="recovery_state_ineligible",
            )
        if _binding_blocks_recovery(binding, claim):
            return self._outcome(
                "blocked",
                MuseErrorCode.THREAD_BINDING_UNSAFE,
                turn_status="blocked",
                send_attempted=attempted,
                safe_to_send=False,
                acceptance="acceptance_unconfirmed",
                role_delivery=_role_receipt(binding),
                history_reconciled=False,
                reconciliation_diagnostic="binding_mismatch",
            )
        try:
            history = await self.client.history(thread_id=binding.thread_id, state_root=context.state_root)
        except MuseError as exc:
            # A pinned nonce has not crossed the send boundary yet.  Preserve
            # that fact in the public result; the history read is retryable and
            # never triggers a send.
            return self._outcome(
                "transient" if not attempted else "uncertain",
                MuseErrorCode.BASELINE_HISTORY_UNAVAILABLE if not attempted else exc.code,
                turn_status="not_sent" if not attempted else "uncertain",
                send_attempted=attempted,
                safe_to_send=not attempted,
                acceptance="acceptance_unconfirmed",
                role_delivery=_role_receipt(binding),
                cause=_cause_from_exception(exc),
                history_reconciled=False,
                reconciliation_diagnostic="history_unavailable",
            )
        nonce = binding.current_turn_nonce or ""
        candidate_nonces = list(
            dict.fromkeys([item for item in (nonce, *reversed(binding.previous_turn_nonces)) if item])
        )
        matched_nonces = [
            candidate
            for candidate in candidate_nonces
            if any(_user_turn_matches(event, candidate) for event in history.events)
        ]
        if not matched_nonces:
            outcome = self._outcome("uncertain", MuseErrorCode.SEND_RESPONSE_UNCORRELATED, turn_status="uncertain", send_attempted=attempted, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding), history_reconciled=False, reconciliation_diagnostic="turn_not_in_history")
            woke = history.vm_was_sleeping or (attempted and await self._recover_sleeping_vm(context))
            outcome.metadata = {**outcome.metadata, "vm_was_sleeping": woke}
            return outcome
        attempted = True
        correlations = [
            _correlate_history(
                history,
                candidate,
                completion_marker=completion_marker,
                accept_without_marker=accept_without_marker,
                related_turn_nonces=tuple(candidate_nonces),
                expected_unmarked_text=expected_unmarked_text,
            )
            for candidate in matched_nonces
        ]
        correlation = next(
            (item for item in correlations if item.status == "confirmed"),
            next(
                (item for item in correlations if item.status == "awaiting_marker"),
                correlations[0],
            ),
        )
        if (correlation.status == "confirmed" and expected_unmarked_text is not None
                and extract_completion_marker(correlation.assistant_text or "", completion_marker)[1].strip()
                != expected_unmarked_text.strip()):
            # A new final response may have arrived during independent verification.
            # Keep its nonce for the ordinary history-only recovery path.
            correlation = replace(correlation, status="awaiting_marker")
        if correlation.status == "confirmed":
            updated = (
                binding
                if preserve_binding
                else replace(
                    binding,
                    current_turn_nonce=None,
                    previous_turn_nonces=(),
                    current_run_id=None,
                    turn_count=binding.turn_count + 1,
                    safe_to_send=True,
                    state="bound",
                    last_acknowledged_nonce_hash=hashlib.sha256(
                        str(binding.current_turn_nonce or "").encode("utf-8")
                    ).hexdigest(),
                    last_acknowledged_run_id=_claim_run_id(claim),
                )
            )
            if not preserve_binding:
                try:
                    await self._persist_binding(binding_key, updated)
                except MuseError:
                    self._unsafe_keys.add(binding_key)
                    return self._outcome(
                        "uncertain",
                        MuseErrorCode.BINDING_PERSIST_FAILED,
                        turn_status="uncertain",
                        send_attempted=True,
                        safe_to_send=False,
                        acceptance="acceptance_unconfirmed",
                        role_delivery=_role_receipt(binding),
                        history_reconciled=False,
                        reconciliation_diagnostic="binding_persist_failed",
                    )
            # The durable nonce still wins over this local cache if the caller
            # cannot atomically persist the recovered output and cleared
            # binding.  Any subsequent execute therefore remains history-only.
            self._unsafe_keys.discard(binding_key)
            outcome = self._outcome(
                "succeeded",
                turn_status="confirmed",
                send_attempted=True,
                safe_to_send=not preserve_binding,
                acceptance="acceptance_confirmed",
                role_delivery=_role_receipt(updated),
                assistant_text=correlation.assistant_text,
                assistant_message_id=correlation.assistant_message_id,
                progress_messages=correlation.progress_messages,
                history_reconciled=True,
                reconciliation_diagnostic="confirmed",
            )
            if (preserve_binding and binding.current_run_id and binding.current_turn_nonce
                    and binding.owner_id and binding.agent_id and binding.revision_id and binding.remote_target_key):
                from .muse_reconcile_receipt import make_receipt
                outcome.metadata = {**outcome.metadata, "muse_reconcile_receipt": make_receipt(asdict(binding))}
            work_id = _bounded_identifier(_claim_value(claim, "work_item_id", ""))
            if work_id and not preserve_binding:
                self._settled[work_id] = outcome
            return outcome
        diagnostic = (
            "awaiting_completion_marker"
            if correlation.status == "awaiting_marker"
            else "history_nonterminal"
            if correlation.status == "nonterminal"
            else "history_unconfirmed"
        )
        outcome = self._outcome(
            "uncertain",
            MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
            turn_status="uncertain" if attempted else "not_sent",
            send_attempted=attempted,
            safe_to_send=False,
            acceptance="acceptance_unconfirmed",
            role_delivery=_role_receipt(binding),
            progress_messages=correlation.progress_messages,
            interim_assistant_text=correlation.assistant_text if correlation.status == "awaiting_marker" else None,
            interim_assistant_message_id=correlation.assistant_message_id if correlation.status == "awaiting_marker" else None,
            history_reconciled=False,
            reconciliation_diagnostic=diagnostic,
        )
        woke = history.vm_was_sleeping or await self._recover_sleeping_vm(context)
        outcome.metadata = {**outcome.metadata, "vm_was_sleeping": woke}
        return outcome

    async def _execute_one(
        self,
        claim: Any,
        runtime: _TurnRuntime,
        *,
        authority: Any | None = None,
        prompt_override: str | None = None,
        turn_nonce_override: str | None = None,
        preserve_binding_on_completion: bool = False,
        send_ordinal: int = 1,
        completion_marker: str | None = None,
    ) -> ExecutionOutcome:
        validation = self._validate_claim(claim, authority=authority)
        if validation is not None:
            return validation
        metadata = _claim_metadata(claim)
        try:
            role = self._role_context(metadata)
        except MuseError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
        prompt = prompt_override if prompt_override is not None else _input_text(metadata)
        if not prompt:
            return self._outcome("blocked", MuseErrorCode.INPUT_MISSING, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
        if (len(prompt) > int(getattr(self.client, "max_text_chars", MAX_MUSE_TEXT_CHARS))
                or muse_text_wire_bytes(prompt) > int(getattr(self.client, "max_text_bytes", MAX_MUSE_SEND_TEXT_BYTES))):
            return self._outcome(
                "blocked",
                MuseErrorCode.INPUT_TOO_LONG,
                turn_status="not_sent",
                send_attempted=False,
                safe_to_send=True,
                acceptance="not_attempted",
            )
        try:
            context = await self._resolve_context(claim, authority=authority)
        except MuseError as exc:
            classification = "blocked" if exc.code in {
                MuseErrorCode.REMOTE_TARGET_DISABLED,
                MuseErrorCode.REMOTE_CAPABILITY_REQUIRED,
                MuseErrorCode.REMOTE_LOCAL_CAPABILITY,
                MuseErrorCode.CREDENTIAL_UNAVAILABLE,
                MuseErrorCode.REMOTE_AUTHENTICATION_FAILED,
                MuseErrorCode.REMOTE_VM_UNBOUND,
                MuseErrorCode.CURRENT_AUTH_MISMATCH,
            } else "transient"
            return self._outcome(classification, exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
        binding_key = self._binding_key(claim)
        try:
            binding = await self._get_binding(binding_key)
        except MuseError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if turn_nonce_override is None and not (binding and _binding_needs_recovery(binding)):
            # Memoized text belongs only to the authorized, durably acknowledged turn.
            # A fresh process has no text, but must still fence a replay of that run.
            previous = self._settled.get(_bounded_identifier(_claim_value(claim, "work_item_id", "")))
            acknowledged = bool(binding and binding.last_acknowledged_run_id
                                and binding.last_acknowledged_run_id == _claim_run_id(claim))
            if previous is not None or acknowledged:
                if previous is not None and acknowledged and not _binding_mismatch(binding, context, role):
                    return previous
                return self._outcome("blocked", MuseErrorCode.THREAD_BINDING_UNSAFE, turn_status="blocked",
                                     send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed")
        if binding is not None and _binding_needs_recovery(binding):
            # A persisted nonce or create intent is authoritative across
            # adapter instances.  Recovery is history-only and must happen
            # before the in-process unsafe-key shortcut.
            if (
                binding.state == _THREAD_CREATE_PENDING
                and binding.thread_id.startswith(_PENDING_THREAD_PREFIX)
                and binding.current_turn_nonce is None
                and binding.turn_count == 0
                and binding.owner_id == context.owner_id
                and binding.vm_id != context.vm_id
            ):
                # An abandoned create intent from a retired VM never created a thread on the
                # current VM and never attempted a send; clear it so the current VM can start fresh.
                try:
                    await self._dispose_binding(binding_key)
                except MuseError:
                    return self._outcome(
                        "uncertain",
                        MuseErrorCode.THREAD_CREATE_UNCERTAIN,
                        turn_status="uncertain",
                        send_attempted=False,
                        safe_to_send=False,
                        acceptance="acceptance_unconfirmed",
                    )
                self._unsafe_keys.discard(binding_key)
                binding = None
            elif binding.state == _THREAD_CREATE_PENDING or binding.thread_id.startswith(_PENDING_THREAD_PREFIX):
                return self._outcome(
                    "blocked" if binding.state == "unsafe" else "uncertain",
                    MuseErrorCode.THREAD_BINDING_UNSAFE if binding.state == "unsafe" else MuseErrorCode.THREAD_CREATE_UNCERTAIN,
                    turn_status="blocked" if binding.state == "unsafe" else "uncertain",
                    send_attempted=False,
                    safe_to_send=False,
                    acceptance="acceptance_unconfirmed",
                )
            else:
                if _binding_blocks_recovery(binding, claim):
                    return self._outcome(
                        "blocked",
                        MuseErrorCode.THREAD_BINDING_UNSAFE,
                        turn_status="blocked",
                        send_attempted=_attempted_for_recovery(binding),
                        safe_to_send=False,
                        acceptance="acceptance_unconfirmed",
                        role_delivery=_role_receipt(binding),
                    )
                if (
                    turn_nonce_override is not None
                    and binding.current_turn_nonce != _bounded_identifier(turn_nonce_override)
                ):
                    return self._outcome(
                        "uncertain",
                        MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
                        turn_status="uncertain",
                        send_attempted=_attempted_for_recovery(binding),
                        safe_to_send=False,
                        acceptance="acceptance_unconfirmed",
                        role_delivery=_role_receipt(binding),
                        history_reconciled=False,
                        reconciliation_diagnostic="tool_loop_nonce_mismatch",
                    )
                # Resolve the server-owned identity again immediately before the
                # recovery history read.  A credential, VM, node, or auth change
                # between admission and recovery must never open the old thread.
                current_context = await self._resolve_context(claim, authority=authority)
                mismatch = _binding_mismatch(binding, current_context, role)
                if mismatch:
                    return self._outcome("blocked", mismatch, turn_status="uncertain", send_attempted=_attempted_for_recovery(binding), safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding))
                return await self._reconcile_binding(
                    claim,
                    binding_key=binding_key,
                    binding=binding,
                    context=current_context,
                    preserve_binding=preserve_binding_on_completion,
                    completion_marker=completion_marker,
                )
        if binding_key in self._unsafe_keys:
            return self._outcome("blocked", MuseErrorCode.THREAD_BINDING_UNSAFE, turn_status="blocked", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if self.privacy_gateway is None:
            # The provider boundary cannot send raw role/user text.  Session
            # integration must inject the server-owned privacy gateway; an
            # omitted gate fails closed before thread creation or send.
            return self._outcome("blocked", MuseErrorCode.OUTBOUND_GATE_REQUIRED, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
        created_intent = False
        try:
            if binding is None:
                # Persist an opaque create intent before the provider can make
                # a remote side effect.  A process loss after session-start
                # therefore cannot look like a missing binding on restart.
                create_intent = MuseBinding(
                    owner_id=context.owner_id,
                    credential_ref=context.credential_ref,
                    vm_id=context.vm_id,
                    node_id=context.node_id,
                    thread_id=f"{_PENDING_THREAD_PREFIX}{uuid.uuid4().hex}",
                    auth_fingerprint=context.auth_fingerprint,
                    role_mode="managed_role" if role else "raw",
                    role_revision_id=role.revision_id if role else None,
                    role_context_sha256=role.role_context_sha256 if role else None,
                    state=_THREAD_CREATE_PENDING,
                    safe_to_send=False,
                    agent_id=context.agent_id,
                    revision_id=context.revision_id,
                    remote_target_key=context.remote_target_key or binding_key,
                ).normalized()
                try:
                    await self._persist_binding(binding_key, create_intent)
                except MuseError:
                    self._unsafe_keys.add(binding_key)
                    return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed")
                created_intent = True
                binding = create_intent
                start = await self.client.session_start(state_root=context.state_root)
                if start.vm_id and start.vm_id != context.vm_id:
                    raise MuseBindingError(MuseErrorCode.THREAD_BINDING_MISMATCH)
                if start.node_id and context.node_id and start.node_id != context.node_id:
                    raise MuseBindingError(MuseErrorCode.THREAD_BINDING_MISMATCH)
                binding = MuseBinding(
                    owner_id=context.owner_id,
                    credential_ref=context.credential_ref,
                    vm_id=context.vm_id,
                    node_id=context.node_id,
                    thread_id=start.thread_id,
                    auth_fingerprint=context.auth_fingerprint,
                    role_mode="managed_role" if role else "raw",
                    role_revision_id=role.revision_id if role else None,
                    role_context_sha256=role.role_context_sha256 if role else None,
                    agent_id=context.agent_id,
                    revision_id=context.revision_id,
                    remote_target_key=context.remote_target_key or binding_key,
                ).normalized()
                try:
                    await self._persist_binding(binding_key, binding)
                except MuseError:
                    self._unsafe_keys.add(binding_key)
                    return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed")
            else:
                mismatch = _binding_mismatch(binding, context, role)
                if mismatch:
                    return self._outcome("blocked", mismatch, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
                if not binding.safe_to_send or binding.state == "unsafe":
                    return self._outcome("blocked", MuseErrorCode.THREAD_BINDING_UNSAFE, turn_status="blocked", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        except MuseError as exc:
            # The specific failure is collapsed into thread_create_uncertain below; keep it as closed
            # labels/numbers (code, command, rc, timing, stage/phase) so the cause is not lost.
            cause = _cause_from_exception(exc)
            if exc.code == MuseErrorCode.THREAD_CREATE_UNCERTAIN:
                self._unsafe_keys.add(binding_key)
                await self._mark_unsafe(binding_key, reason=exc.code, cause=cause)
                return self._outcome("uncertain", exc.code, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause)
            if created_intent and (
                isinstance(exc, (MuseAuthorizationError, MuseContractError, MuseCredentialError, MuseInputError))
                or exc.code in {MuseErrorCode.REMOTE_VM_UNAVAILABLE, MuseErrorCode.RATE_LIMITED}
                or cause.get("stage") in CONNECT_STAGES
            ):
                # The provider rejected or never reached thread creation; clear the local
                # create intent so a later retry after re-authentication, VM wake, or
                # connect-stage failure can proceed safely.
                try:
                    await self._dispose_binding(binding_key)
                except MuseError:
                    self._unsafe_keys.add(binding_key)
                    await self._mark_unsafe(binding_key, reason=exc.code, cause=cause)
                    return self._outcome("uncertain", MuseErrorCode.THREAD_CREATE_UNCERTAIN, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause)
                classification = (
                    "blocked"
                    if isinstance(exc, (MuseAuthorizationError, MuseContractError, MuseCredentialError, MuseInputError))
                    else "transient"
                )
                return self._outcome(classification, exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted", cause=cause)
            if isinstance(exc, MuseTimeoutError) or exc.code in {
                "remote_gateway_error",
                "cli_process_failed",
                "cli_unavailable",
                "invalid_provider_response",
                "thread_create_failed",
                "remote_timeout",
            }:
                self._unsafe_keys.add(binding_key)
                await self._mark_unsafe(binding_key, reason=exc.code, cause=cause)
                return self._outcome("uncertain", MuseErrorCode.THREAD_CREATE_UNCERTAIN, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause)
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted", cause=cause)
        except Exception as exc:
            cause = _cause_from_exception(exc)
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.THREAD_CREATE_UNCERTAIN, cause=cause)
            return self._outcome("uncertain", MuseErrorCode.THREAD_CREATE_UNCERTAIN, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause)

        # Re-resolve the server-owned credential/target immediately before the
        # irreversible provider invocation.  A check made only at admission
        # could otherwise use a revoked credential or a changed VM binding.
        try:
            current_context = await self._resolve_context(claim, authority=authority)
        except MuseError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        mismatch = _binding_mismatch(binding, current_context, role)
        if mismatch:
            return self._outcome("blocked", mismatch, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if _path_key(context.state_root) != _path_key(current_context.state_root):
            return self._outcome("blocked", MuseErrorCode.CURRENT_AUTH_MISMATCH, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        context = current_context

        nonce = _bounded_identifier(turn_nonce_override) if turn_nonce_override is not None else str(uuid.uuid4())
        if not nonce:
            return self._outcome(
                "blocked",
                MuseErrorCode.INPUT_MISSING,
                turn_status="not_sent",
                send_attempted=False,
                safe_to_send=True,
                acceptance="not_attempted",
            )
        try:
            body = _compose_turn_text(prompt, nonce=nonce, role=role, first_turn=binding.turn_count == 0)
            body = await self._protect_outbound(body, nonce=nonce, claim=claim)
            # The Win32 serialized command line check must happen before the
            # nonce becomes durable.  A local length rejection is therefore
            # still a clean, retryable not-sent result.
            self._preflight_send(
                body,
                thread_id=binding.thread_id,
                state_root=context.state_root,
                wait_seconds=self.wait_seconds,
            )
            # Persist the nonce before any send attempt.  A process-success
            # result is never used as proof that this pin was accepted remotely.
            binding = replace(
                binding,
                current_turn_nonce=nonce,
                previous_turn_nonces=(),
                current_run_id=_claim_run_id(claim),
                state=_TURN_PINNED,
                safe_to_send=False,
            )
            await self._persist_binding(binding_key, binding)
        except MuseInputError as exc:
            return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
        except MuseError as exc:
            if exc.code in {MuseErrorCode.OUTBOUND_GATE_REQUIRED, MuseErrorCode.OUTBOUND_GATE_DENIED}:
                return self._outcome("blocked", exc.code, turn_status="not_sent", send_attempted=False, safe_to_send=True, acceptance="not_attempted")
            self._unsafe_keys.add(binding_key)
            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed")
        except Exception:
            self._unsafe_keys.add(binding_key)
            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed")

        # Record the second irreversible boundary before invoking the child
        # process.  A crash after this write is recovered by history only.
        try:
            attempted_binding = replace(binding, state=_TURN_ATTEMPTED, safe_to_send=False)
            await self._persist_binding(binding_key, attempted_binding)
            binding = attempted_binding
        except MuseError:
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.BINDING_PERSIST_FAILED)
            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding))
        except Exception:
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.BINDING_PERSIST_FAILED)
            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=False, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding))

        runtime.process_started = True
        try:
            receipt = await self.client.send(body, thread_id=binding.thread_id, state_root=context.state_root, wait_seconds=self.wait_seconds)
        except MuseError as exc:
            cause = _cause_from_exception(exc)
            cli_failure_diagnostic = _cli_failure_diagnostic_from_exception(
                exc, send_ordinal=send_ordinal
            )
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=exc.code, cause=cause)
            classification = "blocked" if isinstance(exc, MuseAuthorizationError) else "uncertain"
            return self._outcome(
                classification,
                exc.code,
                turn_status="uncertain",
                send_attempted=True,
                safe_to_send=False,
                acceptance="acceptance_unconfirmed",
                cause=cause,
                cli_failure_diagnostic=cli_failure_diagnostic,
            )
        except Exception as exc:
            cause = _cause_from_exception(exc)
            self._unsafe_keys.add(binding_key)
            await self._mark_unsafe(binding_key, reason=MuseErrorCode.SEND_ACCEPTANCE_UNCONFIRMED, cause=cause)
            return self._outcome("uncertain", MuseErrorCode.SEND_ACCEPTANCE_UNCONFIRMED, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", cause=cause)

        deadline = time.monotonic() + self.reconcile_timeout_seconds
        history_cause: dict[str, Any] | None = None
        last_awaiting: _Correlation | None = None
        last_vm_was_sleeping = False
        while True:
            if runtime.cancel_event.is_set():
                if runtime.suspended:
                    return self._outcome("cancelled", "send_suspended", turn_status="local_stopped", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding))
                self._unsafe_keys.add(binding_key)
                await self._mark_unsafe(binding_key, reason=MuseErrorCode.SEND_CANCELLED_LOCAL)
                return self._outcome("cancelled", MuseErrorCode.SEND_CANCELLED_LOCAL, turn_status="local_stopped", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding))
            try:
                current = await self.client.history(thread_id=binding.thread_id, state_root=context.state_root)
            except MuseError as exc:
                history_cause = _cause_from_exception(exc)
                current = None
            except Exception as exc:
                history_cause = _cause_from_exception(exc)
                current = None
            if current is not None:
                last_vm_was_sleeping = current.vm_was_sleeping
                correlation = _correlate_history(
                    current,
                    nonce,
                    completion_marker=completion_marker,
                )
                if correlation.status == "confirmed":
                    confirmed = binding
                    if not preserve_binding_on_completion:
                        confirmed = replace(
                            binding,
                            current_turn_nonce=None,
                            previous_turn_nonces=(),
                            current_run_id=None,
                            turn_count=binding.turn_count + 1,
                            safe_to_send=True,
                            state="bound",
                            last_acknowledged_nonce_hash=hashlib.sha256(
                                nonce.encode("utf-8")
                            ).hexdigest(),
                            last_acknowledged_run_id=_claim_run_id(claim),
                        )
                        try:
                            await self._persist_binding(binding_key, confirmed)
                        except MuseError:
                            self._unsafe_keys.add(binding_key)
                            return self._outcome("uncertain", MuseErrorCode.BINDING_PERSIST_FAILED, turn_status="uncertain", send_attempted=True, safe_to_send=False, acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding))
                    return self._outcome(
                        "succeeded",
                        turn_status="confirmed",
                        send_attempted=receipt.send_attempted,
                        safe_to_send=not preserve_binding_on_completion,
                        acceptance="acceptance_confirmed",
                        role_delivery=_role_receipt(confirmed),
                        assistant_text=correlation.assistant_text,
                        assistant_message_id=correlation.assistant_message_id,
                        progress_messages=correlation.progress_messages,
                    )
                if correlation.status == "awaiting_marker":
                    last_awaiting = correlation
            if time.monotonic() >= deadline:
                break
            try:
                await asyncio.wait_for(runtime.cancel_event.wait(), timeout=max(0.01, self.poll_interval_seconds))
            except asyncio.TimeoutError:
                pass
        self._unsafe_keys.add(binding_key)
        await self._mark_unsafe(binding_key, reason=MuseErrorCode.SEND_ACCEPTANCE_UNCONFIRMED)
        if last_awaiting is not None:
            outcome = self._outcome(
                "uncertain",
                MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
                turn_status="uncertain",
                send_attempted=True,
                safe_to_send=False,
                acceptance="acceptance_unconfirmed",
                role_delivery=_role_receipt(binding),
                progress_messages=last_awaiting.progress_messages,
                interim_assistant_text=last_awaiting.assistant_text,
                interim_assistant_message_id=last_awaiting.assistant_message_id,
                cause=history_cause,
                history_reconciled=False,
                reconciliation_diagnostic="awaiting_completion_marker",
            )
            outcome.metadata = {**outcome.metadata, "vm_was_sleeping": last_vm_was_sleeping}
            return outcome
        return self._outcome(
            "uncertain", MuseErrorCode.SEND_RESPONSE_UNCORRELATED,
            turn_status="uncertain", send_attempted=True, safe_to_send=False,
            acceptance="acceptance_unconfirmed", role_delivery=_role_receipt(binding),
            cause=history_cause,
        )

    def _preflight_send(self, body: str, *, thread_id: str, state_root: Path, wait_seconds: float) -> None:
        callback = getattr(self.client, "preflight_send", None)
        if callable(callback):
            callback(body, thread_id=thread_id, state_root=state_root, wait_seconds=wait_seconds)
            return
        # Keep injected offline clients on the same exact argv contract as the
        # production client.  This fallback performs no process or network
        # work and exists only for narrow test/port doubles.
        try:
            wait = max(0, min(int(float(wait_seconds)), MAX_WAIT_SECONDS))
        except (TypeError, ValueError):
            raise MuseInputError() from None
        executable = str(getattr(self.client, "executable", MUSE_CLI_EXECUTABLE) or MUSE_CLI_EXECUTABLE)
        max_argv_chars = int(getattr(self.client, "max_argv_chars", MAX_WINDOWS_ARG_CHARS))
        if muse_text_wire_bytes(str(body)) > int(getattr(self.client, "max_text_bytes", MAX_MUSE_SEND_TEXT_BYTES)):
            raise MuseInputError(MuseErrorCode.INPUT_TOO_LONG)
        argv = [executable, "send", str(body), "--thread", _bounded_identifier(thread_id), "--wait", str(wait)]
        _validate_allowed_argv(argv)
        _validate_argv_length(argv, max_argv_chars)

    async def _protect_outbound(self, body: str, *, nonce: str, claim: Any = None) -> str:
        """Protect the prompt, then deliver only a verified ephemeral Job credential."""
        metadata = _claim_metadata(claim)
        token = metadata.get("job_gateway_token")
        placeholder = "[AoiTalk temporary Job authorization " + uuid.uuid4().hex + "]"
        authorization = None
        if token is not None:
            from src.jobs.executors.remote_worker_gateway import active_job_token

            def active():
                return active_job_token(
                    token, attempt_id=_claim_run_id(claim) or "", executor="muse",
                    owner_user_id=str(metadata.get("owner_id") or ""),
                )

            if not isinstance(token, str) or not active():
                raise MuseError(MuseErrorCode.OUTBOUND_GATE_DENIED)
            authorization = "Authorization: Bearer " + token
            if body.count(authorization) != 1 or body.count(token) != 1:
                raise MuseError(MuseErrorCode.OUTBOUND_GATE_DENIED)
            # As for the other remote workers, the controller-generated,
            # short-lived capability is separate from ordinary prompt data.
            # Every other character is still subject to the privacy policy.
            body = body.replace(authorization, placeholder)

        gateway = self.privacy_gateway
        callback = gateway if callable(gateway) else getattr(gateway, "protect", None) if gateway is not None else None
        if not callable(callback):
            raise MuseError(MuseErrorCode.OUTBOUND_GATE_REQUIRED)
        try:
            value = await _call_port(
                callback,
                body,
                provider=MUSE_PROVIDER,
                descriptor=dict(MUSE_EGRESS_DESCRIPTOR),
                base_url=MUSE_EXECUTION_TARGET,
                source_kind="muse_remote_turn",
            )
        except MuseError:
            raise
        except Exception:
            # Do not expose privacy implementation details or raw payloads in
            # the public outcome.  The adapter is fail closed.
            raise MuseError(MuseErrorCode.OUTBOUND_GATE_DENIED) from None
        if isinstance(value, str):
            outbound = value
        else:
            outbound = getattr(value, "final_payload", None)
            if outbound is None:
                outbound = getattr(value, "payload", None)
            if isinstance(value, Mapping) and outbound is None:
                outbound = value.get("final_payload", value.get("payload"))
        if not isinstance(outbound, str) or not outbound or nonce not in outbound:
            raise MuseError(MuseErrorCode.OUTBOUND_GATE_DENIED)
        if authorization is not None:
            if outbound.count(placeholder) != 1 or not active():
                raise MuseError(MuseErrorCode.OUTBOUND_GATE_DENIED)
            outbound = outbound.replace(placeholder, authorization)
        return outbound

    def _validate_claim(self, claim: Any, *, authority: Any | None = None) -> ExecutionOutcome | None:
        if not self.supports(claim):
            return self._outcome("blocked", "adapter_mismatch", turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        metadata = _claim_metadata(claim)
        if authority is not None:
            authority_agent = _bounded_identifier(_authority_value(authority, "agent_id", "assigned_agent_id", "target_agent_id"))
            claim_agent = _bounded_identifier(
                metadata.get("agent_id")
                or metadata.get("assigned_agent_id")
                or _claim_value(claim, "assigned_agent_id", None)
                or _claim_value(claim, "agent_id", None)
            )
            if authority_agent and claim_agent and authority_agent != claim_agent:
                return self._outcome("blocked", MuseErrorCode.CURRENT_AUTH_MISMATCH, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
            authority_revision = _bounded_identifier(_authority_value(authority, "revision_id", "agent_revision_id", "assigned_revision_id"))
            claim_revision = _bounded_identifier(
                metadata.get("agent_revision_id")
                or _claim_value(claim, "agent_revision_id", None)
            )
            if authority_revision and claim_revision and authority_revision != claim_revision:
                return self._outcome("blocked", MuseErrorCode.ROLE_REVISION_MISMATCH, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
            authority_target = _bounded_identifier(_authority_value(authority, "remote_target_key", "target_key", "session_id"))
            claim_target = _bounded_identifier(
                metadata.get("remote_target_key")
                or metadata.get("remote_thread_binding_key")
                or _claim_value(claim, "conversation_session_id", None)
                or _claim_value(claim, "session_id", None)
            )
            if authority_target and claim_target and authority_target != claim_target:
                return self._outcome("blocked", MuseErrorCode.CURRENT_AUTH_MISMATCH, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
            allowed_adapters = _authority_allowlist(
                authority,
                "allowed_adapters",
                "allowed_execution_adapters",
                "adapter_allowlist",
                "allowed_adapter_keys",
                "allowlisted_adapters",
                "execution_allowlist",
                "allowlist",
            )
            if allowed_adapters is not None and self.adapter_key.casefold() not in {item.casefold() for item in allowed_adapters}:
                return self._outcome("blocked", MuseErrorCode.CURRENT_AUTH_MISMATCH, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
            allowed_targets = _authority_allowlist(
                authority,
                "allowed_targets",
                "allowed_execution_targets",
                "target_allowlist",
                "allowlisted_targets",
            )
            if allowed_targets is not None and MUSE_EXECUTION_TARGET.casefold() not in {item.casefold() for item in allowed_targets}:
                return self._outcome("blocked", MuseErrorCode.CURRENT_AUTH_MISMATCH, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        caps = {str(item) for item in (_claim_value(claim, "required_capabilities", ()) or ())}
        authority_caps = None
        if authority is not None:
            authority_caps = _claim_value(authority, "required_capabilities", None)
            if authority_caps is None:
                authority_caps = _claim_value(authority, "capabilities", None)
            if authority_caps is None:
                authority_caps = _claim_value(authority, "allowed_capabilities", None)
        if authority_caps is not None:
            caps.update(str(item) for item in (authority_caps or ()))
            pinned_authority_caps = {str(item) for item in (authority_caps or ())}
            if REMOTE_AGENT_DELEGATE not in pinned_authority_caps:
                return self._outcome("blocked", MuseErrorCode.REMOTE_CAPABILITY_REQUIRED, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
            if pinned_authority_caps.intersection({"command_execute", "workspace_read", "workspace_write"}):
                return self._outcome("blocked", MuseErrorCode.REMOTE_LOCAL_CAPABILITY, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if REMOTE_AGENT_DELEGATE not in caps:
            return self._outcome("blocked", MuseErrorCode.REMOTE_CAPABILITY_REQUIRED, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if caps.intersection({"command_execute", "workspace_read", "workspace_write"}):
            return self._outcome("blocked", MuseErrorCode.REMOTE_LOCAL_CAPABILITY, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if str(metadata.get("execution_target") or "") != MUSE_EXECUTION_TARGET:
            return self._outcome("blocked", "execution_target_mismatch", turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        if "provider" in metadata and str(metadata.get("provider") or "") != MUSE_PROVIDER:
            return self._outcome("blocked", MuseErrorCode.INVALID_INPUT, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        # The remote schema intentionally has no local cwd/permission/model
        # knobs.  Even an empty caller-supplied field is invalid because it
        # would make the remote route look like a local provider contract.
        unsupported_fields = (
            "working_directory",
            "cwd",
            "permission_mode",
            "allowed_capabilities",
            "sandbox",
            "model",
            "effort",
            "reasoning_effort",
            "tool_free",
            "native_persona",
        )
        if any(field_name in metadata for field_name in unsupported_fields):
            return self._outcome("blocked", MuseErrorCode.INVALID_INPUT, turn_status="not_sent", send_attempted=False, safe_to_send=False, acceptance="not_attempted")
        return None

    def _role_context(self, metadata: Mapping[str, Any]) -> ManagedRoleContext | None:
        raw = metadata.get("managed_role_context")
        if raw is None and metadata.get("managed_role") is not None:
            raw = metadata.get("managed_role")
        if raw is None:
            if str(metadata.get("role_mode") or "raw") not in {"", "raw"}:
                raise MuseInputError(MuseErrorCode.ROLE_CONTEXT_INVALID)
            return None
        if not isinstance(raw, Mapping):
            raise MuseInputError(MuseErrorCode.ROLE_CONTEXT_INVALID)
        return ManagedRoleContext.from_mapping(raw)

    async def _resolve_context(self, claim: Any, *, authority: Any | None = None) -> MuseCredentialResolution:
        metadata = _claim_metadata(claim)
        authority_owner = _bounded_identifier(_authority_value(authority, "owner_id", "user_id"))
        metadata_owner = _bounded_identifier(metadata.get("owner_id") or metadata.get("user_id"))
        if authority_owner and metadata_owner and authority_owner != metadata_owner:
            raise MuseError(MuseErrorCode.CURRENT_AUTH_MISMATCH)
        owner_id = authority_owner or metadata_owner
        agent_id = _bounded_identifier(
            _authority_value(authority, "agent_id", "assigned_agent_id", "target_agent_id")
            or metadata.get("agent_id")
            or metadata.get("assigned_agent_id")
            or _claim_value(claim, "assigned_agent_id", None)
            or _claim_value(claim, "agent_id", None)
        ) or None
        revision_id = _bounded_identifier(
            _authority_value(authority, "revision_id", "agent_revision_id", "assigned_revision_id")
            or metadata.get("agent_revision_id")
            or _claim_value(claim, "agent_revision_id", None)
        ) or None
        binding_key = self._binding_key(claim)
        remote_target_key = _bounded_identifier(
            _authority_value(authority, "remote_target_key", "target_key", "session_id")
            or metadata.get("remote_target_key")
            or _claim_value(claim, "conversation_session_id", None)
            or _claim_value(claim, "session_id", None)
            or binding_key
        ) or None
        if not owner_id or self.credential_resolver is None:
            raise MuseCredentialError()
        # The credential reference is intentionally absent from this port.
        # It is an opaque value returned by the server-owned resolver, never a
        # selector copied from WorkItem metadata.
        resolver_kwargs = {
            "owner_id": owner_id,
            "agent_id": agent_id,
            "revision_id": revision_id,
            "agent_revision_id": revision_id,
            "remote_target_key": remote_target_key,
            "session_id": remote_target_key,
            "required_capabilities": _claim_value(claim, "required_capabilities", ()),
            "current_authority": authority,
            "authority": authority,
        }
        try:
            raw = await _call_port(self.credential_resolver, **resolver_kwargs)
        except MuseError:
            raise
        except Exception:
            raise MuseCredentialError() from None
        if raw is None:
            raise MuseCredentialError()
        resolved = _coerce_resolution(raw, owner_id=owner_id)
        if self.target_resolver is not None:
            try:
                target_raw = await _call_port(self.target_resolver, **resolver_kwargs, credential=raw)
            except MuseError:
                raise
            except Exception:
                raise MuseCredentialError() from None
            if target_raw is None:
                raise MuseCredentialError()
            resolved = _merge_resolution(resolved, target_raw)
        if self.state_root_resolver is not None:
            try:
                root_raw = await _call_port(self.state_root_resolver, **resolver_kwargs, credential=resolved)
            except MuseError:
                raise
            except Exception:
                raise MuseCredentialError() from None
            if root_raw in (None, ""):
                raise MuseCredentialError()
            if resolved.state_root in (None, ""):
                resolved = replace(resolved, state_root=Path(root_raw))
            elif Path(root_raw) != Path(resolved.state_root):
                raise MuseCredentialError()
        # Authority supplied by the session service is safe to pin onto the
        # normalized context when the resolver intentionally omits duplicate
        # identity fields.  Claim metadata alone is never elevated this way.
        if authority is not None:
            resolved = replace(
                resolved,
                agent_id=resolved.agent_id or agent_id,
                revision_id=resolved.revision_id or revision_id,
                remote_target_key=resolved.remote_target_key or remote_target_key,
            )
        try:
            resolved = resolved.normalized()
        except MuseError:
            raise
        except Exception:
            raise MuseCredentialError() from None
        if resolved.owner_id != owner_id:
            raise MuseCredentialError()
        if authority_owner and resolved.owner_id != authority_owner:
            raise MuseError(MuseErrorCode.CURRENT_AUTH_MISMATCH)
        if agent_id and resolved.agent_id and resolved.agent_id != agent_id:
            raise MuseError(MuseErrorCode.CURRENT_AUTH_MISMATCH)
        if revision_id and resolved.revision_id and resolved.revision_id != revision_id:
            raise MuseError(MuseErrorCode.ROLE_REVISION_MISMATCH)
        if resolved.remote_target_key and remote_target_key and resolved.remote_target_key != remote_target_key:
            raise MuseError(MuseErrorCode.CURRENT_AUTH_MISMATCH)
        if not resolved.remote_target_enabled:
            raise MuseError(MuseErrorCode.REMOTE_TARGET_DISABLED)
        if not resolved.authenticated:
            raise MuseAuthorizationError()
        if not resolved.vm_id:
            raise MuseError(MuseErrorCode.REMOTE_VM_UNBOUND)
        # Caller metadata can pin/verify identity but can never select a VM.
        if metadata.get("vm_id") not in (None, "", resolved.vm_id) or metadata.get("node_id") not in (None, "", resolved.node_id):
            raise MuseError(MuseErrorCode.CURRENT_AUTH_MISMATCH)
        return resolved

    def _binding_key(self, claim: Any) -> str:
        metadata = _claim_metadata(claim)
        raw = (
            metadata.get("remote_target_key")
            or metadata.get("remote_thread_binding_key")
            or metadata.get("thread_binding_key")
            or _claim_value(claim, "conversation_session_id", None)
            or _claim_value(claim, "session_id", None)
            or _claim_value(claim, "concurrency_key", None)
            or _claim_value(claim, "work_item_id", None)
        )
        return _bounded_identifier(raw) or "binding-missing"

    async def _get_binding(self, key: str) -> MuseBinding | None:
        if self.binding_store is None:
            raise MuseError(MuseErrorCode.BINDING_STORE_UNAVAILABLE)
        try:
            value = await _store_call(self.binding_store, ("get_binding", "get"), key)
        except MuseError:
            raise
        except Exception:
            raise MuseError(MuseErrorCode.BINDING_STORE_UNAVAILABLE) from None
        if value is None:
            return None
        if isinstance(value, MuseBinding):
            return value.normalized()
        if isinstance(value, Mapping):
            try:
                return MuseBinding(**dict(value)).normalized()
            except Exception:
                raise MuseBindingError() from None
        raise MuseBindingError()

    async def _persist_binding(self, key: str, binding: MuseBinding) -> None:
        if self.binding_store is None:
            raise MuseError(MuseErrorCode.BINDING_STORE_UNAVAILABLE)
        try:
            await _store_call(self.binding_store, ("persist_binding", "save", "put"), key, binding.normalized())
        except MuseError:
            raise
        except Exception as exc:
            logger.warning("Muse binding persist failed: exception_type=%s", type(exc).__name__)
            raise MuseError(MuseErrorCode.BINDING_PERSIST_FAILED) from None

    async def _mark_unsafe(self, key: str, *, reason: str, cause: Mapping[str, Any] | None = None) -> None:
        if self.binding_store is None:
            return
        try:
            # ``_store_call`` drops keyword arguments a custom store does not declare, so a store
            # without ``cause`` support still receives the unchanged ``reason`` call.
            await _store_call(self.binding_store, ("mark_unsafe", "mark_unusable"), key, reason=reason, cause=cause)
        except Exception:
            logger.debug("Muse binding safety mark failed")

    async def _dispose_binding(self, key: str) -> None:
        if self.binding_store is None:
            raise MuseError(MuseErrorCode.BINDING_STORE_UNAVAILABLE)
        try:
            await _store_call(self.binding_store, ("dispose",), key)
        except MuseError:
            raise
        except Exception:
            raise MuseError(MuseErrorCode.BINDING_PERSIST_FAILED) from None

    @staticmethod
    def _outcome(
        classification: str,
        error_code: str | None = None,
        *,
        turn_status: str,
        send_attempted: bool | None,
        safe_to_send: bool,
        acceptance: str,
        role_delivery: Mapping[str, Any] | None = None,
        assistant_text: str | None = None,
        assistant_message_id: str | None = None,
        progress_messages: Sequence[tuple[str | None, str]] = (),
        interim_assistant_text: str | None = None,
        interim_assistant_message_id: str | None = None,
        cause: Mapping[str, Any] | None = None,
        cli_failure_diagnostic: Mapping[str, Any] | None = None,
        history_reconciled: bool | None = None,
        reconciliation_diagnostic: str | None = None,
    ) -> ExecutionOutcome:
        delivery = dict(role_delivery or _raw_role_receipt())
        # ``send_attempted`` is tri-state: True / False are backed by durable evidence; ``None`` means
        # the record cannot prove either way and must never be read as "attempted".
        attempted = None if send_attempted is None else bool(send_attempted)
        safe_result = {
            "execution_target": MUSE_EXECUTION_TARGET,
            "local_filesystem": False,
            "sandbox": "remote_uncontrolled",
            "turn_status": _safe_code(turn_status),
            "send_attempted": attempted,
            "send_attempted_known": attempted is not None,
            "acceptance": _safe_code(acceptance),
            "safe_to_send": bool(safe_to_send),
            "delivery": delivery,
        }
        truncated = (
            classification == "succeeded"
            and isinstance(assistant_text, str)
            and len(assistant_text) > MAX_MUSE_OUTPUT_CHARS
        )
        original_length = len(assistant_text) if truncated and isinstance(assistant_text, str) else None
        safe_cause = sanitize_cause(cause)
        if safe_cause:
            safe_result["cause"] = safe_cause
        safe_cli_failure = sanitize_cli_failure_diagnostic(cli_failure_diagnostic)
        if safe_cli_failure:
            safe_result["cli_failure_diagnostic"] = safe_cli_failure
        if classification == "succeeded":
            if isinstance(assistant_text, str):
                safe_result["assistant_artifact_complete"] = not truncated
                if assistant_text:
                    safe_result["assistant_text"] = assistant_text[:MAX_MUSE_OUTPUT_CHARS]
            if truncated:
                safe_result["assistant_text_truncated"] = True
                safe_result["assistant_text_original_length"] = original_length
            if isinstance(assistant_message_id, str) and assistant_message_id:
                safe_result["assistant_message_id"] = assistant_message_id[:256]
        elif isinstance(interim_assistant_text, str) and interim_assistant_text:
            safe_result["interim_assistant_text"] = interim_assistant_text[:MAX_MUSE_OUTPUT_CHARS]
            if isinstance(interim_assistant_message_id, str) and interim_assistant_message_id:
                safe_result["interim_assistant_message_id"] = interim_assistant_message_id[:256]
        if progress_messages:
            safe_result["progress_messages"] = [
                {
                    "message_id": (mid[:256] if isinstance(mid, str) and mid else None),
                    "text": str(txt)[:MAX_MUSE_OUTPUT_CHARS],
                }
                for mid, txt in list(progress_messages)[-32:]
                if isinstance(txt, str) and txt.strip()
            ]
        metadata = {
            "provider": MUSE_PROVIDER,
            "adapter_key": MUSE_ADAPTER_KEY,
            "execution_target": MUSE_EXECUTION_TARGET,
            "local_filesystem": False,
            "sandbox": "remote_uncontrolled",
            "turn_status": _safe_code(turn_status),
            "send_attempted": attempted,
            "send_attempted_known": attempted is not None,
            "acceptance": _safe_code(acceptance),
            "safe_to_send": bool(safe_to_send),
            "role_delivery": delivery,
        }
        if safe_cause:
            metadata["cause"] = safe_cause
        if safe_cli_failure:
            metadata["cli_failure_diagnostic"] = safe_cli_failure
        if truncated:
            metadata["assistant_text_truncated"] = True
            metadata["assistant_text_original_length"] = original_length
            metadata["assistant_artifact_complete"] = False
        elif classification == "succeeded" and isinstance(assistant_text, str):
            metadata["assistant_artifact_complete"] = True
        if history_reconciled is not None:
            metadata["history_reconciled"] = bool(history_reconciled)
        if reconciliation_diagnostic:
            metadata["reconciliation_diagnostic"] = _safe_code(
                reconciliation_diagnostic
            )
        return ExecutionOutcome(
            classification=classification,
            result_summary=("Muse remote turn completed" if classification == "succeeded" else "Muse remote turn requires reconciliation" if classification == "uncertain" else "Muse remote turn was not sent"),
            error_code=_safe_code(error_code) if error_code else None,
            error_message=("Muse の VM が起動しませんでした。しばらくしてからやり直してください。"
                           if error_code == MuseErrorCode.REMOTE_VM_UNAVAILABLE else None),
            result=safe_result,
            evidence=({"kind": "muse_delivery", "status": _safe_code(turn_status)},),
            metadata=metadata,
        )


MuseExecutionAdapter = MuseRemoteExecutionAdapter
MuseRemoteAdapter = MuseRemoteExecutionAdapter


@dataclass(frozen=True)
class _Correlation:
    status: str
    assistant_text: str | None = None
    assistant_message_id: str | None = None
    progress_messages: tuple[tuple[str | None, str], ...] = ()


_ANY_COMPLETION_MARKER_RE = re.compile(r"\[\[AOITALK_DONE:[0-9a-f]{32}\]\]")


def strip_any_completion_marker(text: str) -> str:
    """Strip a trailing AoiTalk completion marker when recovering without a saved marker."""
    value = str(text or "")
    match = None
    for candidate in _ANY_COMPLETION_MARKER_RE.finditer(value):
        match = candidate
    if match is None:
        return value
    matched, cleaned = extract_completion_marker(value, match.group(0))
    return cleaned if matched else value


def extract_completion_marker(text: str, marker: str | None) -> tuple[bool, str]:
    """Return ``(matched, cleaned_text)`` when ``marker`` terminates ``text``.

    Only a completion marker on the last non-empty line counts as completion,
    so quoting the marker inside an in-progress acknowledgement cannot close
    the attempt early.
    """
    value = str(text or "")
    if not marker or marker not in value:
        return False, value
    lines = value.splitlines()
    last_idx = None
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].strip():
            last_idx = index
            break
    if last_idx is None:
        return False, value
    last_line = lines[last_idx].strip()
    stripped_last = last_line.strip("`\"' ")
    if stripped_last == marker:
        return True, "\n".join(lines[:last_idx]).strip()
    if stripped_last.endswith(marker):
        pos = last_line.rfind(marker)
        before = last_line[:pos].rstrip(" `\"'")
        prefix_lines = lines[:last_idx] + ([before] if before else [])
        return True, "\n".join(prefix_lines).strip()
    return False, value


def _vm_probe_signal(output: str, returncode: int | None) -> str:
    folded = output.casefold()
    if folded.strip() == "auth" or "auth error" in folded or re.search(r"\b401\b", folded) or returncode == 2:
        return "auth"
    if (folded.strip() == "sleeping"
            or re.search(r"refused websocket upgrade[^\n]*\b(?:502|503|504)\b", folded)
            or "vm unavailable" in folded or "vm_resolution_issue" in folded):
        return "sleeping"
    return ""


async def _default_process_runner(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: str,
    timeout_seconds: float,
) -> MuseProcessResult:
    started = time.monotonic()
    kwargs: dict[str, Any] = {
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": dict(env),
        "cwd": cwd,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        process = await asyncio.create_subprocess_exec(*tuple(argv), **kwargs)
    except FileNotFoundError:
        raise
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=max(0.1, timeout_seconds))
    except asyncio.CancelledError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.communicate()
        raise
    except asyncio.TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.communicate()
        return MuseProcessResult(
            tuple(argv), process.returncode, "", "", True, int((time.monotonic() - started) * 1000),
            classify_cli_stderr("", timed_out=True),
        )
    if len(argv) == 2 and argv[1] in {"status", "wake"}:
        output = stdout.decode("utf-8", errors="replace") + "\n" + stderr.decode("utf-8", errors="replace")
        return MuseProcessResult(tuple(argv), process.returncode, _vm_probe_signal(output, process.returncode))
    return MuseProcessResult(
        tuple(argv),
        process.returncode,
        stdout.decode("utf-8", errors="replace"),
        # stderr text is reduced to closed labels here and is never retained or returned.
        "",
        False,
        int((time.monotonic() - started) * 1000),
        classify_cli_stderr(stderr.decode("utf-8", errors="replace") if stderr else ""),
    )


def _child_environment(state_root: Path) -> dict[str, str]:
    environment = build_aoitalk_subprocess_env()
    # Muse's config/cookie lookup is intentionally scoped to this child.
    environment["HOME"] = str(state_root)
    environment["USERPROFILE"] = str(state_root)
    if state_root.drive:
        environment["HOMEDRIVE"] = state_root.drive
        environment["HOMEPATH"] = str(state_root)[len(state_root.drive) :] or "\\"
    for key in tuple(environment):
        if key.upper() in {
            "MUSE_VM_ID",
            "MUSE_NODE_ID",
            "MUSE_COOKIE",
            "MUSE_COOKIES_FILE",
            "AOITALK_SHARED_HOME",
        }:
            environment.pop(key, None)
    return environment


def _prove_dedicated_home(state_root: Path, environment: Mapping[str, str]) -> None:
    """Gate provider execution on a private, state-root-backed home.

    Setting ``HOME`` alone is not sufficient on Windows: Python and the
    upstream CLI can consult ``USERPROFILE`` or the drive/path pair instead.
    Validate every relevant spelling before the first CLI process starts, and
    reject using the operator's actual home as the provider state root.
    """

    expected = _path_key(state_root)
    for key in ("HOME", "USERPROFILE"):
        value = environment.get(key)
        if not value or _path_key(Path(value)) != expected:
            raise MuseCredentialError(MuseErrorCode.DEDICATED_HOME_REQUIRED)
    if state_root.drive:
        drive = str(environment.get("HOMEDRIVE") or "")
        path = str(environment.get("HOMEPATH") or "")
        if drive.casefold() != state_root.drive.casefold() or _path_key(Path(drive + path)) != expected:
            raise MuseCredentialError(MuseErrorCode.DEDICATED_HOME_REQUIRED)
    try:
        if _path_key(Path.home()) == expected:
            raise MuseCredentialError(MuseErrorCode.DEDICATED_HOME_REQUIRED)
    except MuseError:
        raise
    except Exception:
        raise MuseCredentialError(MuseErrorCode.DEDICATED_HOME_REQUIRED) from None


def _validate_state_root(value: Path | str) -> Path:
    try:
        root = Path(value)
    except (TypeError, ValueError):
        raise MuseCredentialError() from None
    if not root.is_absolute() or not root.is_dir():
        raise MuseCredentialError()
    return root


def _validate_allowed_argv(argv: Sequence[str]) -> None:
    # The executable is deployment configuration (tests may inject an
    # absolute fake path); only the subcommand/argument shape is admitted.
    if not argv:
        raise MuseInputError()
    command = str(argv[1]) if len(argv) > 1 else ""
    if command in {"--version", "--help"}:
        return
    if len(argv) == 3 and argv[2] == "--help" and command in {"session-start", "history", "send"}:
        return
    if command in {"session-start", "status", "wake"} and len(argv) == 2:
        return
    if command == "send" and len(argv) == 7 and argv[3] == "--thread" and argv[5] == "--wait":
        return
    if command == "history" and len(argv) >= 4 and argv[2] == "--thread" and tuple(argv[4:]) == _HISTORY_OPTIONS:
        return
    raise MuseInputError("unsupported_cli_route")


def _validate_argv_length(argv: Sequence[str], limit: int) -> None:
    try:
        # ``CreateProcessW`` consumes one serialized UTF-16 command line.  A
        # Python character count underestimates astral characters and ignores
        # the quotes/backslash escaping added by Windows argv parsing.
        serialized = subprocess.list2cmdline([str(item) for item in argv])
        serialized_units = len(serialized.encode("utf-16-le", errors="strict")) // 2
    except (UnicodeEncodeError, UnicodeError):
        raise MuseInputError(MuseErrorCode.INPUT_TOO_LONG) from None
    # Include the terminating UTF-16 NUL used by CreateProcessW.  This is a
    # conservative preflight against the documented 32,767 unit limit.
    if serialized_units + 1 > int(limit):
        raise MuseInputError(MuseErrorCode.INPUT_TOO_LONG)


def _annotate(
    exc: MuseError,
    *,
    command: str | None = None,
    started: float | None = None,
    result: MuseProcessResult | None = None,
    cause_type: str | None = None,
) -> MuseError:
    """Attach closed-vocabulary process evidence to an error without overwriting earlier evidence."""

    if exc.command is None and command:
        exc.command = command
    if exc.duration_ms is None:
        if result is not None:
            exc.duration_ms = max(0, int(result.duration_ms or 0))
        elif started is not None:
            exc.duration_ms = max(0, int((time.monotonic() - started) * 1000))
    if result is not None:
        if exc.returncode is None and result.returncode is not None:
            exc.returncode = int(result.returncode)
        if exc.diagnostics is None and result.diagnostics is not None:
            exc.diagnostics = dict(result.diagnostics)
        if exc.stderr_evidence is None and result.stderr_evidence is not None:
            exc.stderr_evidence = dict(result.stderr_evidence)
        if result.timed_out:
            exc.timed_out = True
    if cause_type and exc.cause_type is None:
        exc.cause_type = closed_exception_type(cause_type)
    return exc


def _error_from_process(result: MuseProcessResult) -> MuseError:
    if result.timed_out or result.returncode == 4:
        error: MuseError = MuseTimeoutError()
    elif any((result.diagnostics or {}).get(key) == 429 for key in ("gateway_status", "http_status")):
        error = MuseGatewayError(MuseErrorCode.RATE_LIMITED)
    elif result.returncode == 2:
        error = MuseAuthorizationError()
    elif (result.diagnostics or {}).get("stderr_class") == "vm_unavailable":
        error = MuseGatewayError(MuseErrorCode.REMOTE_VM_UNAVAILABLE)
    elif result.returncode == 3:
        error = MuseGatewayError()
    elif result.returncode in (None, 127):
        error = MuseProcessError(MuseErrorCode.CLI_UNAVAILABLE)
    else:
        error = MuseProcessError()
    return _annotate(error, command=command_label(result.argv), result=result)


def _cause_from_exception(exc: BaseException) -> dict[str, Any]:
    """Closed cause record for an exception raised at the CLI boundary (no message text)."""

    if isinstance(exc, MuseError):
        return build_cause(
            cause_code=exc.code, command=exc.command, returncode=exc.returncode, duration_ms=exc.duration_ms,
            timed_out=exc.timed_out, diagnostics=exc.diagnostics, cause_type=exc.cause_type,
        )
    return build_cause(cause_code="unhandled_exception", cause_type=type(exc).__name__)


def _cli_failure_diagnostic_from_exception(
    exc: BaseException,
    *,
    send_ordinal: int,
) -> dict[str, Any] | None:
    """Keep bounded, redacted process evidence only for an abnormal CLI exit."""

    if not isinstance(exc, MuseError):
        return None
    if not (exc.timed_out or (exc.returncode is not None and exc.returncode != 0)):
        return None
    evidence = dict(exc.stderr_evidence or {})
    evidence.update(
        {
            "returncode": exc.returncode,
            "send_ordinal": send_ordinal,
            "cause": _cause_from_exception(exc),
        }
    )
    return sanitize_cli_failure_diagnostic(evidence)


def _parse_json_payload(text: str, *, allow_empty: bool) -> Any:
    value = str(text or "").strip()
    if not value:
        if allow_empty:
            return {}
        raise MuseProtocolError()
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        lines: list[Any] = []
        for line in value.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                lines.append(json.loads(line))
            except json.JSONDecodeError:
                raise MuseProtocolError() from None
        if not lines:
            raise MuseProtocolError()
        return lines[0] if len(lines) == 1 else lines


def _extract_history_events(payload: Any) -> list[Mapping[str, Any]]:
    # The v0.3.2 CLI returns the raw ``chat.history`` object.  Accepting the
    # old generic ``events``/``messages`` wrappers here makes a malformed or
    # unrelated provider response look like a valid history snapshot.
    if not isinstance(payload, Mapping):
        raise MuseProtocolError()
    value = payload.get("chat_events")
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise MuseProtocolError()
    if any(not isinstance(item, Mapping) for item in value):
        raise MuseProtocolError()
    return [dict(item) for item in value[:MAX_HISTORY_EVENTS]]


def _correlate_history(
    current: MuseHistorySnapshot,
    nonce: str,
    *,
    completion_marker: str | None = None,
    accept_without_marker: bool = False,
    related_turn_nonces: tuple[str, ...] = (),
    expected_unmarked_text: str | None = None,
) -> _Correlation:
    # A fresh persisted nonce anchors the turn even when earlier turns remain
    # in the thread. A second user event or ambiguous reply still fails closed.
    events = current.events
    user_indexes = [index for index, event in enumerate(events) if _user_turn_matches(event, nonce)]
    if len(user_indexes) != 1:
        return _Correlation("uncertain")
    user_index = user_indexes[0]
    user = events[user_index]
    user_id = _event_id(user)
    if completion_marker:
        return _correlate_history_with_marker(
            events,
            user_index=user_index,
            user_id=user_id,
            nonce=nonce,
            completion_marker=completion_marker,
            accept_without_marker=accept_without_marker,
            related_turn_nonces=related_turn_nonces,
            expected_unmarked_text=expected_unmarked_text,
        )
    competing = False
    ambiguous_assistant = False
    nonterminal_assistant = False
    assistant_event_count = 0
    assistant_candidates: list[tuple[int, str, str | None]] = []
    for index in range(user_index + 1, len(events)):
        event = events[index]
        if _event_is_user(event):
            competing = True
            break
        if not _event_is_assistant(event):
            continue
        assistant_event_count += 1
        # Self-referential replies are proactive/background messages. A
        # non-empty reference to this turn's nonce-bearing user is also valid
        # provider history; references to any other event remain ambiguous.
        if _event_is_proactive(event):
            ambiguous_assistant = True
            continue
        if _event_reply_to(event) and not _assistant_targets_user(
            event,
            user_id=user_id,
            nonce=nonce,
        ) and not _assistant_replies_own_execution(event):
            ambiguous_assistant = True
            continue
        text = _event_text(event)
        if not text:
            ambiguous_assistant = True
            continue
        if not _assistant_is_terminal(event):
            status = _assistant_status(event)
            if status in {None, "nonterminal"}:
                nonterminal_assistant = True
            else:
                # Empty or unknown provider state must never become success.
                ambiguous_assistant = True
            continue
        assistant_candidates.append((index, text, _event_id(event)))
    if competing:
        return _Correlation("uncertain")
    if assistant_event_count != 1:
        return _Correlation("uncertain")
    if ambiguous_assistant or len(assistant_candidates) != 1:
        if nonterminal_assistant and not assistant_candidates and not ambiguous_assistant:
            return _Correlation("nonterminal")
        if not assistant_candidates and not ambiguous_assistant and not nonterminal_assistant:
            # No assistant event is evidence only that the history did not
            # confirm a reply. It does not establish why the reply is absent.
            return _Correlation("uncertain")
        return _Correlation("uncertain")
    _assistant_index, assistant_text, assistant_message_id = assistant_candidates[0]
    return _Correlation(
        "confirmed",
        assistant_text=assistant_text,
        assistant_message_id=assistant_message_id,
    )


def _correlate_history_with_marker(
    events: tuple[Mapping[str, Any], ...],
    *,
    user_index: int,
    user_id: str | None,
    nonce: str,
    completion_marker: str,
    accept_without_marker: bool = False,
    related_turn_nonces: tuple[str, ...] = (),
    expected_unmarked_text: str | None = None,
) -> _Correlation:
    competing = False
    nonterminal_assistant = False
    seen_assistant_ids: set[str] = set()
    marked_candidates: list[tuple[int, str, str | None]] = []
    progress_candidates: list[tuple[int, str, str | None]] = []
    for index in range(user_index + 1, len(events)):
        event = events[index]
        if _event_is_user(event):
            competing = not any(_user_turn_matches(event, known) for known in related_turn_nonces if known != nonce)
            break
        if not _event_is_assistant(event):
            continue
        text = _event_text(event)
        has_marker = bool(text and extract_completion_marker(text, completion_marker)[0])
        if _event_is_proactive(event):
            continue
        reply_to = _event_reply_to(event)
        if (
            reply_to
            and not _assistant_targets_user(event, user_id=user_id, nonce=nonce)
            and not _assistant_replies_own_execution(event)
            and reply_to not in seen_assistant_ids
        ):
            continue
        if not text:
            continue
        if not _assistant_is_terminal(event):
            status = _assistant_status(event)
            if status in {None, "nonterminal"}:
                nonterminal_assistant = True
            continue
        message_id = _event_id(event)
        if message_id:
            seen_assistant_ids.add(message_id)
        if has_marker:
            marked_candidates.append((index, text, message_id))
        else:
            progress_candidates.append((index, text, message_id))
    if competing:
        return _Correlation("uncertain")
    if marked_candidates:
        final_index, assistant_text, assistant_message_id = marked_candidates[-1]
        progress = tuple((mid, txt) for idx, txt, mid in progress_candidates if idx < final_index)
        return _Correlation(
            "confirmed",
            assistant_text=assistant_text,
            assistant_message_id=assistant_message_id,
            progress_messages=progress,
        )
    if (accept_without_marker and progress_candidates and not nonterminal_assistant
            and (expected_unmarked_text is None or progress_candidates[-1][1].strip() == expected_unmarked_text.strip())):
        final_index, assistant_text, assistant_message_id = progress_candidates[-1]
        progress = tuple((mid, txt) for idx, txt, mid in progress_candidates if idx < final_index)
        return _Correlation(
            "confirmed",
            assistant_text=assistant_text,
            assistant_message_id=assistant_message_id,
            progress_messages=progress,
        )
    if progress_candidates:
        _last_index, last_text, last_id = progress_candidates[-1]
        progress = tuple((mid, txt) for _idx, txt, mid in progress_candidates)
        return _Correlation(
            "awaiting_marker",
            assistant_text=last_text,
            assistant_message_id=last_id,
            progress_messages=progress,
        )
    if nonterminal_assistant:
        return _Correlation("nonterminal")
    return _Correlation("uncertain")


def _assistant_targets_user(event: Mapping[str, Any], *, user_id: str | None, nonce: str) -> bool:
    """Return true only for an assistant with an explicit turn relation."""

    reply_to = _event_reply_to(event)
    if reply_to:
        return bool((user_id and reply_to == user_id) or (not user_id and nonce and nonce in reply_to))
    # Some Muse payloads carry the nonce in a turn object instead of exposing
    # a reply_to field.  That remains defensible because the nonce is unique.
    return bool(nonce and _event_contains(event, nonce))


def _assistant_replies_own_execution(event: Mapping[str, Any]) -> bool:
    reply_to = _event_reply_to(event)
    if not reply_to:
        return False
    metadata = _event_payload(event).get("metadata")
    if isinstance(metadata, Mapping):
        execution_id = metadata.get("root_message_execution_id")
        if isinstance(execution_id, str) and execution_id == reply_to:
            return True
    return _event_id(event) == f"assistant-msg-{reply_to}"


def _event_is_user(event: Mapping[str, Any]) -> bool:
    return _event_name(event) == "message.user"


def _event_is_assistant(event: Mapping[str, Any]) -> bool:
    return _event_name(event) == "message.assistant"


def _event_is_proactive(event: Mapping[str, Any]) -> bool:
    if not _event_is_assistant(event):
        return False
    reply_to = _event_reply_to(event)
    message_id = _event_id(event)
    return bool(reply_to and message_id and reply_to == message_id)


def _event_role(event: Mapping[str, Any]) -> str:
    value = event.get("role") or event.get("sender_role") or event.get("author_role")
    for nested_key in ("message", "author", "sender", "actor"):
        nested = event.get(nested_key)
        if isinstance(nested, Mapping):
            value = value or nested.get("role") or nested.get("type")
    return str(value or "").casefold().strip()


def _event_type(event: Mapping[str, Any]) -> str:
    value = event.get("event_name") or event.get("type") or event.get("event") or event.get("event_type") or event.get("kind") or ""
    return str(value).casefold().strip()


def _event_name(event: Mapping[str, Any]) -> str:
    return str(event.get("event_name") or "").casefold().strip()


def _event_payload(event: Mapping[str, Any]) -> Mapping[str, Any]:
    value = event.get("payload")
    return value if isinstance(value, Mapping) else {}


def _event_text(event: Mapping[str, Any]) -> str:
    payload = _event_payload(event)
    for key in ("display_text", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _event_id(event: Mapping[str, Any]) -> str | None:
    for source in (event, _event_payload(event)):
        for key in ("message_id", "messageId", "id"):
            value = source.get(key)
            if isinstance(value, Mapping):
                value = value.get("message_id") or value.get("messageId") or value.get("id")
            if value not in (None, ""):
                return str(value)
    return None


def _event_reply_to(event: Mapping[str, Any]) -> str | None:
    for source in (event, _event_payload(event)):
        for key in ("reply_to_message_id", "replyToMessageId", "reply_to"):
            value = source.get(key)
            if isinstance(value, Mapping):
                value = value.get("message_id") or value.get("messageId") or value.get("id")
            if value not in (None, ""):
                return str(value)
    return None


def _is_terminal_event(event: Mapping[str, Any]) -> bool:
    status = _event_payload(event).get("status")
    return isinstance(status, str) and status.casefold().replace("-", "_") in _TERMINAL_STATES


def _assistant_status(event: Mapping[str, Any]) -> str | None:
    payload = _event_payload(event)
    if "status" not in payload:
        return None
    value = payload.get("status")
    if not isinstance(value, str) or not value.strip():
        return "unknown"
    normalized = value.casefold().replace("-", "_").strip()
    if normalized in _TERMINAL_STATES:
        return "completed"
    if normalized in _NON_TERMINAL_STATES:
        return "nonterminal"
    return "unknown"


def _assistant_is_terminal(event: Mapping[str, Any]) -> bool:
    status = _assistant_status(event)
    return status == "completed"


def _terminal_matches_turn(
    event: Mapping[str, Any],
    *,
    nonce: str,
    user_id: str | None,
    assistant_id: str | None,
) -> bool:
    """Reject a terminal marker that explicitly belongs to another turn."""

    if nonce and _event_contains(event, nonce):
        return True
    reply_to = _event_reply_to(event)
    if reply_to:
        return reply_to in {item for item in (user_id, assistant_id) if item}
    explicit_refs = _event_target_references(event)
    if explicit_refs:
        return bool({item for item in (user_id, assistant_id) if item}.intersection(explicit_refs))
    # Muse history commonly emits an unqualified ``turn.completed`` event
    # after a defensibly linked assistant message.  The caller only reaches
    # this fallback after rejecting every unlinked assistant event.
    return True


def _event_target_references(event: Mapping[str, Any]) -> set[str]:
    values: set[str] = set()
    for key in (
        "user_id",
        "userId",
        "assistant_id",
        "assistantId",
        "target_id",
        "targetId",
        "turn_id",
        "turnId",
    ):
        value = event.get(key)
        if isinstance(value, Mapping):
            value = value.get("id") or value.get("message_id") or value.get("messageId")
        if value not in (None, ""):
            values.add(str(value))
    return values


def _user_turn_matches(event: Mapping[str, Any], nonce: str) -> bool:
    """Match the envelope, not a quoted nonce in a report-recovery request."""
    if not nonce or not _event_is_user(event):
        return False
    text = _event_text(event).lstrip()
    if text.startswith("[AoiTalk managed role context]"):
        _, separator, text = text.partition("[/AoiTalk managed role context]")
        if not separator:
            return False
        text = text.lstrip()
    match = re.match(r"\[aoitalk-turn:([^\]\r\n]+)\]", text)
    if match:
        return match.group(1) == nonce
    # Historical provider records without the envelope retain their old
    # correlation behavior; a quoted envelope is never a new turn.
    if "[aoitalk-turn:" in text:
        return False
    return _event_contains(event, nonce)


def _event_contains(value: Any, needle: str) -> bool:
    if isinstance(value, str):
        return needle in value
    if isinstance(value, Mapping):
        return any(_event_contains(item, needle) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return any(_event_contains(item, needle) for item in value)
    return False


def _compose_turn_text(prompt: str, *, nonce: str, role: ManagedRoleContext | None, first_turn: bool) -> str:
    if not prompt or not nonce:
        raise MuseInputError()
    prefix = f"[aoitalk-turn:{nonce}]"
    if role is not None and first_turn:
        prefix = (
            "[AoiTalk managed role context]\n"
            f"role_revision_id: {role.revision_id}\n"
            f"role_context_sha256: {role.role_context_sha256}\n"
            f"{role.text}\n"
            "[/AoiTalk managed role context]\n\n"
            + prefix
        )
    value = f"{prefix}\n{prompt}"
    if len(value) > MAX_MUSE_TEXT_CHARS or muse_text_wire_bytes(value) > MAX_MUSE_SEND_TEXT_BYTES:
        raise MuseInputError(MuseErrorCode.INPUT_TOO_LONG)
    return value


def muse_text_wire_bytes(text: str) -> int:
    """Bytes the pinned muse-cli puts in its single send frame for ``text``.

    Mirrors ``json.dumps(body).encode()`` in muse_cli/gateway.py: the default
    ASCII escaping turns each non-ASCII BMP character into ``\\uXXXX`` (six
    bytes) and each astral character into a surrogate pair (twelve bytes).
    """

    return len(json.dumps(str(text)).encode("ascii"))


_FIT_NONCE_PLACEHOLDER = "0" * 36  # str(uuid.uuid4())
_FIT_THREAD_PLACEHOLDER = "t" * 256  # longest _bounded_identifier


def muse_send_limits(client: Any | None = None) -> tuple[int, int, int, str]:
    """Return the effective (chars, frame text bytes, argv units, executable)."""

    max_chars = min(MAX_MUSE_TEXT_CHARS, int(getattr(client, "max_text_chars", MAX_MUSE_TEXT_CHARS)))
    max_bytes = min(MAX_MUSE_SEND_TEXT_BYTES, int(getattr(client, "max_text_bytes", MAX_MUSE_SEND_TEXT_BYTES)))
    max_argv = int(getattr(client, "max_argv_chars", MAX_WINDOWS_ARG_CHARS))
    executable = str(getattr(client, "executable", MUSE_CLI_EXECUTABLE) or MUSE_CLI_EXECUTABLE)
    return max_chars, max_bytes, max_argv, executable


def muse_prompt_fits(prompt: str, client: Any | None = None) -> bool:
    """Side-effect-free check that a raw-role job prompt fits every send limit.

    Mirrors :meth:`MuseRemoteExecutionAdapter.execute`: the turn nonce prefix,
    the character limit, the JSON-escaped frame bytes and the serialized
    Win32 command line, with the longest nonce and thread identifier.
    """

    max_chars, max_bytes, max_argv, executable = muse_send_limits(client)
    text = str(prompt or "")
    if not text or len(text) > max_chars or muse_text_wire_bytes(text) > max_bytes:
        return False
    try:
        body = _compose_turn_text(text, nonce=_FIT_NONCE_PLACEHOLDER, role=None, first_turn=False)
        if len(body) > max_chars or muse_text_wire_bytes(body) > max_bytes:
            return False
        _validate_argv_length(
            [executable, "send", body, "--thread", _FIT_THREAD_PLACEHOLDER, "--wait", str(MAX_WAIT_SECONDS)],
            max_argv,
        )
    except MuseInputError:
        return False
    return True


def _role_receipt(binding: MuseBinding) -> dict[str, Any]:
    if binding.role_mode == "managed_role":
        return {
            "mode": "managed_role",
            "mechanism": "first_turn_user_prefix",
            "role_revision_id": binding.role_revision_id,
            "role_context_sha256": binding.role_context_sha256,
            "system_prompt_applied": False,
            "native_persona_replaced": False,
            "adherence_guaranteed": False,
            "limitation": "Muse CLI has no system prompt flag; role text was sent in the first user turn.",
        }
    return _raw_role_receipt()


def _raw_role_receipt() -> dict[str, Any]:
    return {
        "mode": "raw",
        "mechanism": "none",
        "system_prompt_applied": False,
        "native_persona_replaced": False,
        "adherence_guaranteed": False,
    }


def _binding_mismatch(binding: MuseBinding, context: MuseCredentialResolution, role: ManagedRoleContext | None) -> str | None:
    if binding.owner_id != context.owner_id or binding.credential_ref != context.credential_ref or binding.vm_id != context.vm_id or binding.node_id != context.node_id:
        return MuseErrorCode.THREAD_BINDING_MISMATCH
    if binding.auth_fingerprint != context.auth_fingerprint:
        return MuseErrorCode.CURRENT_AUTH_MISMATCH
    if context.agent_id and binding.agent_id != context.agent_id:
        return MuseErrorCode.CURRENT_AUTH_MISMATCH
    if context.revision_id and binding.revision_id != context.revision_id:
        return MuseErrorCode.ROLE_REVISION_MISMATCH
    if context.remote_target_key and binding.remote_target_key and binding.remote_target_key != context.remote_target_key:
        return MuseErrorCode.THREAD_BINDING_MISMATCH
    expected_mode = "managed_role" if role else "raw"
    if binding.role_mode != expected_mode:
        return MuseErrorCode.ROLE_REVISION_MISMATCH
    if role and (binding.role_revision_id != role.revision_id or binding.role_context_sha256 != role.role_context_sha256):
        return MuseErrorCode.ROLE_REVISION_MISMATCH
    return None


def _binding_send_attempted(binding: MuseBinding | None) -> bool | None:
    """Evidence-backed answer to "was a send attempted?" for a binding that has no turn nonce.

    ``True``  - the durable ``send_attempted`` boundary was written (right before the CLI send).
    ``False`` - the thread was never created (create intent / pending id).  The turn nonce is only
                persisted after the thread exists, so no send can have happened.
    ``None``  - the record cannot prove either way (no binding, bound or unsafe with a real thread).
                Callers must treat it as unknown and never as "attempted".
    """

    if binding is None:
        return None
    if binding.state == _TURN_ATTEMPTED:
        return True
    if binding.state == _THREAD_CREATE_PENDING or binding.thread_id.startswith(_PENDING_THREAD_PREFIX):
        return False
    return None


def _attempted_for_recovery(binding: MuseBinding) -> bool | None:
    """send_attempted for a recovery outcome: unchanged inference while a turn nonce is pinned,
    durable evidence only (never a guess of ``True``) when there is no nonce."""

    if binding.current_turn_nonce:
        return binding.state in {_TURN_ATTEMPTED, "unsafe"}
    return _binding_send_attempted(binding)


def _binding_needs_recovery(binding: MuseBinding) -> bool:
    return bool(
        binding.current_turn_nonce
        or binding.state in {_THREAD_CREATE_PENDING, _TURN_PINNED, _TURN_ATTEMPTED, "unsafe"}
        or binding.thread_id.startswith(_PENDING_THREAD_PREFIX)
    )


def _binding_blocks_recovery(binding: MuseBinding, claim: Any) -> bool:
    """True only for the facts that make history-only recovery unsafe.

    Recovery never resends, so a same-run ambiguous send (timeout, acceptance
    unconfirmed) must stay recoverable by reading history.  A binding is
    blocked only when its run pin is missing (legacy row) or belongs to a
    different run, and when the local send boundary itself was cancelled.
    """

    if not _binding_run_matches(binding, claim):
        return True
    if not _bounded_identifier(binding.current_run_id):
        return True
    return str(binding.unsafe_reason or "") == MuseErrorCode.SEND_CANCELLED_LOCAL


async def _call_port(port: Any, *args: Any, **kwargs: Any) -> Any:
    callback = getattr(port, "resolve", None) if not callable(port) else port
    if callback is None:
        raise MuseCredentialError()
    try:
        signature = inspect.signature(callback)
        if not any(item.kind is inspect.Parameter.VAR_KEYWORD for item in signature.parameters.values()):
            kwargs = {key: value for key, value in kwargs.items() if key in signature.parameters}
    except (TypeError, ValueError):
        pass
    value = callback(*args, **kwargs)
    return await value if inspect.isawaitable(value) else value


async def _store_call(store: Any, names: Sequence[str], *args: Any, **kwargs: Any) -> Any:
    callback = next((getattr(store, name, None) for name in names if callable(getattr(store, name, None))), None)
    if callback is None:
        raise MuseError(MuseErrorCode.BINDING_STORE_UNAVAILABLE)
    try:
        signature = inspect.signature(callback)
        if not any(item.kind is inspect.Parameter.VAR_KEYWORD for item in signature.parameters.values()):
            kwargs = {key: value for key, value in kwargs.items() if key in signature.parameters}
    except (TypeError, ValueError):
        pass
    value = callback(*args, **kwargs)
    return await value if inspect.isawaitable(value) else value


def _coerce_resolution(value: Any, *, owner_id: str) -> MuseCredentialResolution:
    if isinstance(value, MuseCredentialResolution):
        return value
    if not isinstance(value, Mapping):
        raise MuseCredentialError()
    try:
        return MuseCredentialResolution(
            owner_id=str(value.get("owner_id") or owner_id),
            # The resolver owns this opaque reference.  A missing value is
            # rejected by ``normalized`` rather than filled from claim data.
            credential_ref=str(value.get("credential_ref") or ""),
            state_root=value.get("state_root"),
            vm_id=str(value.get("vm_id") or ""),
            node_id=str(value.get("node_id")) if value.get("node_id") not in (None, "") else None,
            auth_fingerprint=str(value.get("auth_fingerprint") or value.get("credential_identity_hash") or ""),
            authenticated=bool(value.get("authenticated")),
            remote_target_enabled=bool(value.get("remote_target_enabled", value.get("target_enabled", value.get("enabled", False)))),
            agent_id=str(value.get("agent_id") or value.get("assigned_agent_id")) if value.get("agent_id") or value.get("assigned_agent_id") else None,
            revision_id=str(value.get("revision_id") or value.get("agent_revision_id")) if value.get("revision_id") or value.get("agent_revision_id") else None,
            remote_target_key=str(value.get("remote_target_key") or value.get("target_key")) if value.get("remote_target_key") or value.get("target_key") else None,
        )
    except Exception:
        raise MuseCredentialError() from None


def _merge_resolution(base: MuseCredentialResolution, value: Any) -> MuseCredentialResolution:
    if isinstance(value, MuseCredentialResolution):
        extra = value
        return replace(
            base,
            state_root=extra.state_root or base.state_root,
            vm_id=extra.vm_id or base.vm_id,
            node_id=extra.node_id or base.node_id,
            auth_fingerprint=extra.auth_fingerprint or base.auth_fingerprint,
            authenticated=extra.authenticated,
            remote_target_enabled=extra.remote_target_enabled,
            agent_id=extra.agent_id or base.agent_id,
            revision_id=extra.revision_id or base.revision_id,
            remote_target_key=extra.remote_target_key or base.remote_target_key,
        )
    if not isinstance(value, Mapping):
        raise MuseCredentialError()
    return replace(
        base,
        state_root=value.get("state_root") or base.state_root,
        vm_id=str(value.get("vm_id") or base.vm_id),
        node_id=str(value.get("node_id")) if value.get("node_id") not in (None, "") else base.node_id,
        auth_fingerprint=str(value.get("auth_fingerprint") or value.get("credential_identity_hash") or base.auth_fingerprint),
        authenticated=bool(value.get("authenticated", base.authenticated)),
        remote_target_enabled=bool(value.get("remote_target_enabled", value.get("target_enabled", value.get("enabled", base.remote_target_enabled)))),
        agent_id=str(value.get("agent_id") or value.get("assigned_agent_id") or base.agent_id) if value.get("agent_id") or value.get("assigned_agent_id") or base.agent_id else None,
        revision_id=str(value.get("revision_id") or value.get("agent_revision_id") or base.revision_id) if value.get("revision_id") or value.get("agent_revision_id") or base.revision_id else None,
        remote_target_key=str(value.get("remote_target_key") or value.get("target_key") or base.remote_target_key) if value.get("remote_target_key") or value.get("target_key") or base.remote_target_key else None,
    )


def _claim_metadata(claim: Any) -> Mapping[str, Any]:
    value = _claim_value(claim, "metadata", {})
    return value if isinstance(value, Mapping) else {}


def _claim_value(claim: Any, name: str, default: Any = None) -> Any:
    if isinstance(claim, Mapping):
        return claim.get(name, default)
    return getattr(claim, name, default)


def _claim_run_id(claim: Any) -> str | None:
    metadata = _claim_metadata(claim)
    raw = (
        metadata.get("current_run_id")
        or _claim_value(claim, "current_run_id", None)
        or _claim_value(claim, "run_id", None)
        or _claim_value(claim, "source_id", None)
    )
    return _bounded_identifier(raw) if raw else None


def _binding_run_matches(binding: MuseBinding, claim: Any) -> bool:
    claim_run_id = _claim_run_id(claim)
    binding_run_id = _bounded_identifier(binding.current_run_id) if binding.current_run_id else None
    return bool(claim_run_id and binding_run_id and claim_run_id == binding_run_id)


def _authority_value(authority: Any, *names: str) -> Any:
    """Read immutable authority fields without promoting claim aliases."""

    if authority is None:
        return None
    for name in names:
        value = _claim_value(authority, name, None)
        if value not in (None, ""):
            return value
    nested = _claim_value(authority, "current_authority", None)
    if nested is not None and nested is not authority:
        return _authority_value(nested, *names)
    return None


def _authority_allowlist(authority: Any, *names: str) -> set[str] | None:
    if authority is None:
        return None
    for name in names:
        marker = object()
        value = _claim_value(authority, name, marker)
        if value is marker:
            continue
        if isinstance(value, str):
            values = {value}
        elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)):
            values = {str(item) for item in value}
        elif isinstance(value, Mapping):
            values = {str(key) for key, enabled in value.items() if enabled}
        else:
            values = set()
        return {item.strip() for item in values if item and item.strip()}
    nested = _claim_value(authority, "current_authority", None)
    if nested is not None and nested is not authority:
        return _authority_allowlist(nested, *names)
    return None


def _input_text(metadata: Mapping[str, Any]) -> str:
    for key in ("prompt", "input_text", "text", "user_text", "message"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _find_string(value: Any, keys: Sequence[str]) -> str | None:
    if isinstance(value, Mapping):
        for key in keys:
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item.strip()
        for item in value.values():
            found = _find_string(item, keys)
            if found:
                return found
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for item in value:
            found = _find_string(item, keys)
            if found:
                return found
    return None


def _extract_version(value: str) -> str | None:
    match = re.search(r"(?<!\d)(\d+\.\d+\.\d+)(?!\d)", str(value or ""))
    return match.group(1) if match else None


def _bounded_identifier(value: Any, *, max_length: int = 256) -> str:
    text = str(value or "").strip()
    if len(text) > max_length or not text or not _IDENTIFIER_RE.fullmatch(text):
        return ""
    return text


def _safe_hash(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if _SHA256_RE.fullmatch(text) else ""


def _safe_identity(value: Any) -> str:
    text = str(value or "").strip()
    if _SHA256_RE.fullmatch(text.lower()):
        return text.lower()
    return _bounded_identifier(text)


def _safe_code(value: Any) -> str:
    text = str(value or "").strip().casefold().replace("-", "_")
    return text[:96] if re.fullmatch(r"[a-z0-9_.:]+", text[:96]) else "muse_error"


def _path_key(value: Path) -> str:
    return os.path.normcase(os.path.abspath(str(value)))


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


__all__ = [
    "EgressGate",
    "ExecutionOutcome",
    "InMemoryMuseBindingStore",
    "ManagedRoleContext",
    "MuseAuthorizationError",
    "MuseBinding",
    "MuseBindingError",
    "MuseBindingStore",
    "MuseCredentialError",
    "MuseCredentialResolution",
    "MuseError",
    "MuseErrorCode",
    "MuseGatewayError",
    "MuseHistorySnapshot",
    "MuseInputError",
    "MuseProcessError",
    "MuseProcessResult",
    "MuseProtocolError",
    "MuseProviderDescriptor",
    "MuseRemoteAdapter",
    "MuseRemoteClient",
    "MuseRemoteExecutionAdapter",
    "MuseRemoteTarget",
    "MuseSendReceipt",
    "MuseSessionStart",
    "MuseTimeoutError",
    "MuseTurnStatus",
    "MAX_MUSE_OUTPUT_CHARS",
    "MAX_MUSE_SEND_FRAME_BYTES",
    "MAX_MUSE_SEND_TEXT_BYTES",
    "extract_completion_marker",
    "strip_any_completion_marker",
    "muse_prompt_fits",
    "muse_send_limits",
    "muse_text_wire_bytes",
    "MuseExecutionAdapter",
    "MUSE_ADAPTER_KEY",
    "MUSE_CLI_VERSION",
    "MUSE_EXECUTION_TARGET",
    "MUSE_EGRESS_DESCRIPTOR",
    "MUSE_PROVIDER",
    "MUSE_PROVIDER_DESCRIPTOR",
    "MUSE_REMOTE_PROVIDER_DESCRIPTOR",
    "REMOTE_AGENT_DELEGATE",
]
