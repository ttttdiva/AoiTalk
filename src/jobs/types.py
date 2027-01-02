"""Shared value types for the Job / Step / Attempt engine and executors.

The controller and executors share these types without importing ORM or provider code.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Awaitable, Callable, Literal, Mapping, Protocol, Sequence


# --------------------------------------------------------------------------- #
# Enumerations
# --------------------------------------------------------------------------- #


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    WAITING_CHILD = "waiting_child"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


JOB_TERMINAL_STATUSES = frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED})


class StepKind(str, Enum):
    PLAN = "plan"
    WORK = "work"
    REVIEW = "review"
    REVISE = "revise"
    RETURN = "return"
    TEAM_REPLY = "team_reply"


#: Which route role a step kind uses when the revision's route_policy is
#: resolved.  ``plan``/``review``/``revise``/``work`` may be overridden per
#: revision; an empty role inherits ``chat``.
STEP_KIND_ROUTE_ROLE: Mapping[StepKind, str] = {
    StepKind.PLAN: "plan",
    StepKind.WORK: "work",
    StepKind.REVIEW: "review",
    StepKind.REVISE: "work",
    StepKind.RETURN: "chat",
    StepKind.TEAM_REPLY: "chat",
}


class FailureClass(str, Enum):
    """Normalized attempt failure classification produced by executors."""

    QUOTA_EXHAUSTED = "quota_exhausted"  # 402, insufficient_quota, CLI usage limit, pool exhausted
    RATE_LIMITED = "rate_limited"  # 429 without quota semantics
    UNAVAILABLE = "unavailable"  # connection, 5xx, executable missing, model not found
    AUTHENTICATION = "authentication"  # CLI / provider sign-in expired or missing: a person has to sign in again
    TIMEOUT_PRE_EFFECT = "timeout_pre_effect"  # timed out before any side effect / first output
    TIMEOUT = "timeout"  # timed out after side effects started
    INVALID_OUTPUT = "invalid_output"  # output did not satisfy the step's output schema
    CONTEXT_LENGTH = "context_length"  # required input does not fit after recovery
    TOOL_DENIED = "tool_denied"  # required tool / capability not available on this executor
    ETHICS_FILTER_DECLINED = "ethics_filter_declined"  # designated model declared a safety/ethics/policy refusal
    INTERRUPTED = "interrupted"  # process restart, lease loss, cancellation by recovery
    CANCELLED = "cancelled"  # explicit user / engine cancellation
    BUDGET_EXCEEDED = "budget_exceeded"
    PERMANENT = "permanent"  # anything else; this route is done, try the next route


#: Failure classes that may continue on the next route entry when the
#: attempt did not commit side effects.
DEFAULT_FALLBACK_CLASSES = frozenset(
    {
        FailureClass.QUOTA_EXHAUSTED,
        FailureClass.RATE_LIMITED,
        FailureClass.UNAVAILABLE,
        FailureClass.AUTHENTICATION,
        FailureClass.TIMEOUT_PRE_EFFECT,
        FailureClass.INVALID_OUTPUT,
        FailureClass.CONTEXT_LENGTH,
        FailureClass.TOOL_DENIED,
        FailureClass.ETHICS_FILTER_DECLINED,
        FailureClass.PERMANENT,
    }
)


class SideEffects(str, Enum):
    NONE = "none"  # nothing outside the executor's own context changed
    STARTED = "started"  # workspace edits, tool calls or external writes may have happened
    COMMITTED = "committed"  # the attempt's result is durably recorded (artifact / commit)


ToolMode = Literal["native", "mcp", "text_loop", "none"]


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RouteEntry:
    """One entry of an ordered route list.

    ``executor`` is an executor id registered in ``src/jobs/executors/registry.py``:
    ``api_llm`` | ``local_llm`` | ``pool`` | ``claude_code`` | ``codex`` |
    ``antigravity`` | ``grok``.
    """

    executor: str
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    pool: str | None = None
    connection_ref: str | None = None
    options: Mapping[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        return ":".join(str(part or "") for part in (self.executor, self.provider, self.model, self.effort, self.pool, self.options.get("billing") if self.provider in {
            "openai",
            "openrouter",
            # edition:personal begin free-team
            "hiapi",
            # edition:personal end free-team
        } else None))


@dataclass(frozen=True)
class RoutePlan:
    """Frozen at attempt 1 of a step; later attempts walk ``entries`` in order."""

    entries: Sequence[RouteEntry]
    fallback_on: frozenset[FailureClass] = DEFAULT_FALLBACK_CLASSES
    allow_paid_fallback: bool = False


# --------------------------------------------------------------------------- #
# Executor capabilities and inputs
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ExecutorCapabilities:
    tools: ToolMode
    resumable: bool
    sandbox: bool
    workspace_write: bool
    usage_reporting: bool
    #: Identifier shared by all routes that draw on the same quota /
    #: account (e.g. ``openai:subscription``).  On ``QUOTA_EXHAUSTED`` the
    #: engine skips later entries with the same scope.
    quota_scope: str
    #: Billing class used for ``allow_paid_fallback``: free | subscription | paid | local
    billing: Literal["free", "subscription", "paid", "local"]
    structured_output: bool = False
    #: Emits a machine-readable record of commands performed by the executor.
    command_evidence: bool = False
    # The adapter must enforce the read-only workspace and scoped tool grants.
    scoped_parallel_read: bool = False
    # The adapter launches a local CLI whose own tools operate on the PC.
    native_workspace: bool = False
    # Host tool calls use the controller's filesystem and command authorization.
    scoped_workspace_write: bool = False
    #: Which AoiTalk tools this executor can hand to an Attempt: ``all`` (every
    #: exposed tool), ``workspace`` (file / Job-read tools only) or ``none``.
    job_tools: Literal["all", "workspace", "none"] = "all"
    # This CLI can disable its own tools and start without the Job checkout.
    isolated_decision: bool = False
    # The bound owner's Desktop can operate the host outside the Job broker.
    owner_desktop: bool = False
    live_input: bool = False


@dataclass(frozen=True)
class WorkspaceSpec:
    path: str
    write: bool
    allowed_paths: Sequence[str] = ()
    git_base_ref: str | None = None
    #: Additional directories the attempt may write to (always also listed in ``allowed_paths``).
    write_paths: tuple[str, ...] = ()
    #: Commands may run even though managed file writes are disabled.
    commands: bool = False
    #: Only the controller-validated, writable Job worktree may receive agent commits.
    #: This does not grant access to any other ref or remote.
    git_commit_branch: str | None = None


@dataclass(frozen=True)
class AttemptBudget:
    max_tokens: int | None = None
    max_cost_micros: int | None = None
    timeout_seconds: float | None = None
    max_tool_rounds: int | None = None

    def measured_usage_exhausted(self, usage: "Usage") -> bool:
        """Known usage is a lower bound; never turn unknown usage into a measured zero."""
        return ((self.max_tokens is not None and
                 usage.input_tokens + usage.output_tokens >= self.max_tokens)
                or (self.max_cost_micros is not None and usage.cost_micros is not None
                    and usage.cost_micros >= self.max_cost_micros))


@dataclass(frozen=True)
class ContextDocument:
    """A durable input the executor must present to the model."""

    kind: str  # dossier | step_output | artifact | instruction | memory | human_answer
    title: str
    text: str
    ref: str | None = None


@dataclass(frozen=True)
class AttemptInput:
    attempt_id: str
    job_id: str
    step_id: str
    step_kind: StepKind
    attempt_number: int
    owner_user_id: str
    agent_id: str
    agent_revision_id: str
    project_id: str | None
    route: RouteEntry
    system_prompt: str
    instruction: str
    documents: Sequence[ContextDocument]
    #: Tool ids the assignee revision allows for this step (already
    #: intersected with capability ceiling).  Executors expose the subset
    #: they can provide.
    tool_ids: Sequence[str]
    workspace: WorkspaceSpec | None
    budget: AttemptBudget
    #: JSON schema the output must satisfy (plan / review steps).  ``None``
    #: means free text.
    output_schema: Mapping[str, Any] | None = None
    #: Present when resuming a resumable executor.
    resume_handle: Mapping[str, Any] | None = None
    #: Present when a previous attempt was interrupted after side effects
    #: started; the executor must put this before the instruction.
    interrupted_summary: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    input_id: str | None = None
    on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class AttemptHandle:
    attempt_id: str
    executor: str
    #: Opaque, JSON-serializable state needed to ``wait`` / ``resume`` /
    #: ``cancel`` (CLI session id, worktree path, remote thread, task id).
    state: Mapping[str, Any]


@dataclass(frozen=True)
class AttemptProgress:
    summary: str
    partial_output: str | None = None
    tool_calls: int = 0
    commit_hash: str | None = None
    side_effects: SideEffects = SideEffects.NONE
    resume_handle: Mapping[str, Any] | None = None
    # Tool calls the Agent authority guard refused in this Attempt so far
    # (``{"tool", "reason_code", "detail"?, "decision_layer"?}``).
    tool_denials: Sequence[Mapping[str, Any]] = ()
    # Tool calls this Attempt has made so far, as bounded evidence records
    # (``src/jobs/tool_evidence.py``): name, argument summary, ok, result summary.
    tool_records: Sequence[Mapping[str, Any]] = ()
    dispatched_provider: str | None = None
    dispatched_model: str | None = None
    # The Attempt's transcript entries since the last report (``src/jobs/transcript.py``): agent messages,
    # tool starts and ends, thinking and status, already bounded for storage.
    transcript: Sequence[Mapping[str, Any]] = ()
    # The whole text handed to the agent, and its section manifest (kept for the conversation view).
    prompt_text: str | None = None
    prompt_manifest: Mapping[str, Any] | None = None
    # A bounded stream preview may omit its prefix; keep the measured full length.
    partial_output_total_chars: int | None = None
    usage: Usage | None = None
    usage_ids: tuple[str, ...] = ()
    # Transport facts, never a Step outcome or authorization to replay work.
    cli_turn_closed: bool = False
    cli_submission_digest: str | None = None
    cli_consultation: str | None = None


def _count(value: Any) -> int:
    """A non-negative integer count; anything else is 0 (never a guess)."""
    return value if type(value) is int and value >= 0 else 0


def _basis(value: Any) -> str | None:
    return value[:64] if isinstance(value, str) and value else None


@dataclass(frozen=True)
class Usage:
    """Measured model usage with per-field knownness.

    A numeric value is always the known lower bound of what was consumed.
    The ``*_known`` flag says whether that value is a measured, exact
    amount (``True``) or only a lower bound whose remainder is unmeasured
    (``False``).  A missing measurement must never be read as an exact
    zero: bare ``Usage()`` means "nothing is known", not "nothing was
    spent".  Use :meth:`known_zero` for a proven zero (pre-dispatch
    failure, local control, child completion, read-only reconciliation)
    and :meth:`measured` / :meth:`from_persisted` for measured or saved
    values.  Unknown fields stay sticky when usages are merged.

    ``estimated_*`` is a separate, clearly labelled size-based estimate for a
    transport that reports no token counts (``estimate_basis`` names the
    method).  It is never added to ``input_tokens`` / ``output_tokens``, never
    makes a ``*_known`` flag true, and no budget, quota or billing decision
    reads it: it exists only so aggregation and audits can see roughly how
    much was exchanged.  ``estimate_basis is None`` means nothing was
    estimated, which is not a known zero.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    requests: int = 0
    cost_micros: int | None = None
    provider: str | None = None
    model: str | None = None
    input_known: bool = False
    output_known: bool = False
    cached_known: bool = False
    requests_known: bool = False
    cost_known: bool = False
    estimated_input_tokens: int = 0
    estimated_output_tokens: int = 0
    estimate_basis: str | None = None

    @classmethod
    def known_zero(cls, *, provider: str | None = None, model: str | None = None) -> "Usage":
        """An explicitly proven zero: nothing was dispatched, so nothing
        was spent.  Only for pre-dispatch failures, local control, child
        completion and read-only reconciliation."""
        return cls(provider=provider, model=model, input_known=True, output_known=True,
                   cached_known=True, requests_known=True, cost_known=True)

    @classmethod
    def measured(cls, *, input_tokens: int = 0, output_tokens: int = 0,
                 cached_input_tokens: int = 0, requests: int = 0,
                 cost_micros: int | None = None, provider: str | None = None,
                 model: str | None = None) -> "Usage":
        """Usage whose numeric fields were actually reported.  A missing
        cost (``None``) is unmeasured, never a known zero; pass an explicit
        ``cost_micros=0`` only when zero cost is itself measured."""
        return cls(input_tokens=input_tokens, output_tokens=output_tokens,
                   cached_input_tokens=cached_input_tokens, requests=requests,
                   cost_micros=cost_micros, provider=provider, model=model,
                   input_known=True, output_known=True, cached_known=True,
                   requests_known=True, cost_known=cost_micros is not None)

    @classmethod
    def from_persisted(cls, payload) -> "Usage":
        """Rebuild a saved usage record.  Old payloads carry no knownness
        flags, so their numbers are kept as lower bounds and marked
        unknown: an old ambiguous record is never fabricated into a known
        value.  Payloads saved with flags round-trip them."""
        data = dict(payload or {})
        cost = data.get("cost_micros")
        return cls(
            input_tokens=int(data.get("input_tokens") or 0),
            output_tokens=int(data.get("output_tokens") or 0),
            cached_input_tokens=int(data.get("cached_input_tokens") or 0),
            requests=int(data.get("requests") or 0),
            cost_micros=None if cost is None else int(cost),
            provider=data.get("provider"),
            model=data.get("model"),
            input_known=bool(data.get("input_known")),
            output_known=bool(data.get("output_known")),
            cached_known=bool(data.get("cached_known")),
            requests_known=bool(data.get("requests_known")),
            cost_known=bool(data.get("cost_known")),
            estimated_input_tokens=_count(data.get("estimated_input_tokens")),
            estimated_output_tokens=_count(data.get("estimated_output_tokens")),
            estimate_basis=_basis(data.get("estimate_basis")),
        )

    def with_estimate(self, *, input_tokens: int = 0, output_tokens: int = 0, basis: str) -> "Usage":
        """Attach a size-based estimate for the fields that were not measured.

        A field already known (measured or a proven zero) takes no estimate,
        and a usage that already carries an estimate is returned unchanged, so
        applying the same exchange twice never counts it twice.  The measured
        numbers and every ``*_known`` flag stay as they were.
        """
        if self.estimate_basis is not None:
            return self
        add_input = 0 if self.input_known else _count(input_tokens)
        add_output = 0 if self.output_known else _count(output_tokens)
        if not (add_input or add_output):
            return self
        return replace(self, estimated_input_tokens=add_input, estimated_output_tokens=add_output,
                       estimate_basis=basis)

    def merged(self, other: "Usage") -> "Usage":
        """Add two usages.  Numbers always add (each is a lower bound);
        a field stays known only when it is known on both sides, so one
        unknown round keeps the total unknown while preserving the known
        lower bound.  Cost stays ``None`` only when neither side reported
        any cost value."""
        if self.cost_micros is None and other.cost_micros is None:
            cost = None
        else:
            cost = (self.cost_micros or 0) + (other.cost_micros or 0)
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cached_input_tokens=self.cached_input_tokens + other.cached_input_tokens,
            requests=self.requests + other.requests,
            cost_micros=cost,
            provider=self.provider or other.provider,
            model=self.model or other.model,
            input_known=self.input_known and other.input_known,
            output_known=self.output_known and other.output_known,
            cached_known=self.cached_known and other.cached_known,
            requests_known=self.requests_known and other.requests_known,
            cost_known=self.cost_known and other.cost_known,
            estimated_input_tokens=self.estimated_input_tokens + other.estimated_input_tokens,
            estimated_output_tokens=self.estimated_output_tokens + other.estimated_output_tokens,
            estimate_basis=(self.estimate_basis if other.estimate_basis in (None, self.estimate_basis)
                            else other.estimate_basis if self.estimate_basis is None else "mixed"),
        )

    @property
    def is_fully_known(self) -> bool:
        return (self.input_known and self.output_known and self.cached_known
                and self.requests_known and self.cost_known)


@dataclass(frozen=True)
class ArtifactRef:
    kind: str  # text | json | file | diff | commit | url
    title: str
    #: Inline content for text/json artifacts (bounded by the engine), or a
    #: path / hash / url for others.
    content: str | None = None
    path: str | None = None
    sha256: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AttemptResult:
    status: Literal["succeeded", "failed", "interrupted"]
    output_text: str
    output_json: Mapping[str, Any] | None
    artifacts: Sequence[ArtifactRef]
    usage: Usage
    side_effects: SideEffects
    failure_class: FailureClass | None = None
    error_message: str | None = None
    resume_handle: Mapping[str, Any] | None = None
    evidence: Mapping[str, Any] = field(default_factory=dict)

    #: Confirmed utterance for transports with multiple messages. None uses output_text;
    #: an empty string explicitly reports that the transport did not confirm an utterance.
    final_message_text: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.status == "succeeded"


class ProgressCallback(Protocol):
    async def __call__(self, progress: AttemptProgress) -> None: ...


# --------------------------------------------------------------------------- #
# Steps authored by dedicated application modules
# --------------------------------------------------------------------------- #


Difficulty = Literal["light", "standard", "hard"]


