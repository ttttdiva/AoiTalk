"""
バックエンド非依存のツール定義

OpenAI API, Gemini API, CLI, SGLang 等のどのバックエンドでも
使える統一的なツール定義を提供する。
"""
from dataclasses import dataclass, field
from copy import deepcopy
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)
from types import UnionType
import asyncio
import contextvars
import inspect
import re


def coerce_boolean_argument(tool_name: str, argument: str, value: Any) -> Any:
    """Return a real bool for a schema ``boolean`` argument or reject it.

    Providers sometimes serialize booleans as the JSON strings ``"True"`` /
    ``"false"``; a bare truthiness test would read ``"False"`` as true.  Only
    those exact spellings are recovered.  ``None`` stays "not supplied" and any
    other value is a recoverable argument error instead of a guessed bool.
    """

    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        token = value.strip().casefold()
        if token == "true":
            return True
        if token == "false":
            return False
    raise ToolArgumentValidationError(
        tool_name,
        code="tool_argument_invalid",
        argument_names=(argument,),
    )


@dataclass
class ToolParam:
    """ツールパラメータの定義"""
    name: str
    type: str  # "string", "integer", "number", "boolean", "array", "object"
    description: str = ""
    required: bool = True
    default: Any = None
    enum: Optional[List[str]] = None
    schema: Optional[Dict[str, Any]] = None


def argument_target_digest(arguments: Any) -> str:
    """Digest (never the value) of the file/path target a call names.

    Rejected arguments are redacted, so this is the only safe key that lets a
    corrected retry of the same target be matched to the rejection.
    """

    if not isinstance(arguments, Mapping):
        return ""
    for key in ("path", "file_path"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            import hashlib
            import re

            text = value.strip().strip("`'\"").replace("\\", "/")
            while text.startswith("./"):
                text = text[2:]
            text = re.sub(r"/{2,}", "/", text).rstrip("/").casefold()
            return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    return ""


_SCOPE_FIELDS = (
    ("start_line", "start_digest", None),
    ("end_line", "end_digest", None),
    ("offset", "offset_digest", 0),
    ("max_chars", "max_chars_digest", 5000),
)


def argument_correlation(arguments: Any, tool_name: str = "") -> Dict[str, str]:
    """Digests (never values) of the fields identifying what a read call asks for.

    Only well-typed fields are included, so a retry may correct a field that
    was the reason for the rejection without losing the correlation. For
    ``read_file`` each scope field (independent optional endpoints plus the
    character window) is recorded with its default when omitted, so
    "omitted" and an explicit different value stay distinguishable.
    """

    import hashlib

    def digest(value: Any) -> str:
        return "sha256:" + hashlib.sha256(repr(value).encode("utf-8")).hexdigest()

    result: Dict[str, str] = {}
    target = argument_target_digest(arguments)
    if target:
        result["target_digest"] = target
    if not isinstance(arguments, Mapping):
        return result
    query = arguments.get("query")
    if isinstance(query, str) and query.strip():
        result["query_digest"] = "sha256:" + hashlib.sha256(query.encode("utf-8")).hexdigest()
    for field, key, default in _SCOPE_FIELDS:
        value = arguments.get(field)
        if value is None:
            if tool_name == "read_file":
                result[key] = digest(default)
        elif type(value) is int:
            # -1 and omission both mean "to end of file".
            result[key] = digest(None if field == "end_line" and value == -1 else value)
    return result


ARGUMENT_REJECTION_CODES = frozenset({
    "tool_argument_invalid",
    "tool_argument_unknown",
    "tool_argument_conflict",
    "tool_argument_missing",
})
_ARGUMENT_REJECTION_DIGEST_KEYS = (
    "target_digest",
    "query_digest",
    "start_digest",
    "end_digest",
    "offset_digest",
    "max_chars_digest",
)
_ARGUMENT_REJECTION_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
AUTHORITY_DENIAL_CODES = frozenset(
    {
        "authority_revalidation_failed",
        "authority_scope_denied",
        "capability_grant_invalid",
        "capability_not_in_ceiling",
        "capability_revalidation_failed",
        "capability_unresolved",
        "execution_identity_missing",
        "human_anchor_mismatch",
        "memory_scope_denied",
        "pack_not_allowed",
        "pack_unknown",
        "project_reference_unresolved",
        "project_scope_denied",
        "resource_scope_denied",
        "resource_discovery_required",
        "run_missing",
        "run_scope_invalid",
        "run_scope_mismatch",
        "run_scope_missing",
        "subagent_scope_denied",
        "tool_owner_unknown",
        "work_lease_invalid",
    }
)
AUTHORITY_DECISION_LAYERS = frozenset(
    {
        "capability_resolver",
        "execution_identity",
        "human_anchor",
        "memory_scope",
        "project_scope",
        "resource_scope",
        "root_scope",
        "run_scope",
        "subagent_scope",
        "tool_pack",
        "work_lease",
        "worker_scope",
    }
)
_AUTHORITY_IDENTIFIER_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
SAFE_CODE_RE = re.compile(r"[a-z][a-z0-9_]{2,63}")


@dataclass(frozen=True)
class ToolFailureInfo:
    """Safe, fixed-vocabulary classification of a tool exception."""

    code: str
    hint: str = ""
    category: str = "tool_error"
    system_failure: bool = True


def _safe_identifier(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    return text if SAFE_CODE_RE.fullmatch(text) else fallback


def classify_tool_exception(
    exc: BaseException,
    *,
    tool_name: str = "",
) -> ToolFailureInfo:
    """Classify any tool exception into a fixed code and secret-free hint."""

    # 1. Explicit opt-in safe_code / safe_hint on the exception itself.
    raw_safe_code = getattr(exc, "safe_code", None)
    if isinstance(raw_safe_code, str) and SAFE_CODE_RE.fullmatch(raw_safe_code.strip()):
        raw_hint = getattr(exc, "safe_hint", None)
        hint = (
            raw_hint.strip()[:200]
            if isinstance(raw_hint, str) and raw_hint.strip()
            else ""
        )
        raw_sf = getattr(exc, "safe_system_failure", None)
        return ToolFailureInfo(
            code=raw_safe_code.strip(),
            hint=hint,
            category="tool_error",
            system_failure=raw_sf if isinstance(raw_sf, bool) else True,
        )

    # 2. Framework / known domain exceptions.
    if isinstance(exc, ToolArgumentValidationError):
        return ToolFailureInfo(
            code=_safe_identifier(getattr(exc, "code", ""), "tool_argument_invalid"),
            hint="引数の名前・型・必須項目を確認してください。",
            category="invalid_input",
        )
    if isinstance(exc, AgentAuthorityDeniedError):
        return ToolFailureInfo(
            code=_safe_identifier(getattr(exc, "reason_code", ""), "agent_authority_denied"),
            hint="この操作は現在の権限範囲で許可されていません。",
            category="permission",
        )
    if isinstance(exc, ToolPolicyDeniedError):
        return ToolFailureInfo(
            code=_safe_identifier(getattr(exc, "code", ""), "tool_policy_denied"),
            hint="",
            category="policy",
        )

    try:
        from ..services.task_management._shared import TaskManagementError
    except Exception:
        TaskManagementError = None  # type: ignore[assignment]
    if TaskManagementError is not None and isinstance(exc, TaskManagementError):
        detail = getattr(exc, "detail", None)
        detail_code = detail.get("code") if isinstance(detail, Mapping) else None
        if isinstance(detail_code, str) and SAFE_CODE_RE.fullmatch(detail_code.strip()):
            return ToolFailureInfo(
                code=detail_code.strip(),
                hint="タスク操作の条件または対象を確認してください。",
                category="task_management",
            )
        status = getattr(exc, "status_code", 400)
        if status == 404:
            code, hint = "task_not_found", "指定されたタスクまたは対象が見つかりません。"
        elif status == 403:
            code, hint = "task_permission_denied", "このタスク操作の権限がありません。"
        elif status == 409:
            code, hint = "task_conflict", "既存のタスク状態と競合しています。"
        elif isinstance(status, int) and status >= 500:
            code, hint = "task_service_unavailable", "タスク管理サービスが一時的に利用できません。"
        else:
            code, hint = "task_validation_error", "タスクの入力値（日時・ID・プロジェクト等）を確認してください。"
        return ToolFailureInfo(code=code, hint=hint, category="task_management")

    browser_exc_types: list[tuple[type, str]] = []
    try:
        from ..services.browser_agent_models import BrowserAgentError

        browser_exc_types.append((BrowserAgentError, "browser_agent_failed"))
    except Exception:
        pass
    try:
        from ..services.pc_bridge_store import PcBridgeError

        browser_exc_types.append((PcBridgeError, "pc_bridge_error"))
    except Exception:
        pass
    try:
        from pc_bridge.edge import EdgeBridgeError

        browser_exc_types.append((EdgeBridgeError, "pc_bridge_error"))
    except Exception:
        pass
    try:
        from ..services.candidate_decision_service import CandidateDecisionError

        browser_exc_types.append((CandidateDecisionError, "browser_agent_failed"))
    except Exception:
        pass
    for exc_type, fallback_code in browser_exc_types:
        if isinstance(exc, exc_type):
            raw_text = str(exc).strip()
            code = raw_text if SAFE_CODE_RE.fullmatch(raw_text) else fallback_code
            return ToolFailureInfo(code=code, hint="", category="browser_agent")

    # 3. Standard Python exceptions (by type only; never include raw message/path).
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return ToolFailureInfo(
            code="tool_timeout",
            hint="処理が時間内に完了しませんでした。",
            category="timeout",
        )
    if isinstance(exc, PermissionError):
        return ToolFailureInfo(
            code="permission_denied",
            hint="この操作の権限がありません。",
            category="permission",
        )
    if isinstance(exc, FileNotFoundError):
        return ToolFailureInfo(
            code="resource_not_found",
            hint="指定された対象が見つかりません。",
            category="not_found",
        )
    if isinstance(exc, LookupError):
        return ToolFailureInfo(
            code="resource_not_found",
            hint="指定された対象が見つかりません。",
            category="not_found",
        )
    if isinstance(exc, (ValueError, TypeError)):
        return ToolFailureInfo(
            code="invalid_input",
            hint="引数の形式または値を確認してください。",
            category="invalid_input",
        )
    if isinstance(exc, (ConnectionError, OSError)):
        return ToolFailureInfo(
            code="io_or_connection_error",
            hint="外部接続または入出力に失敗しました。",
            category="io",
        )
    return ToolFailureInfo(code="unexpected_tool_error", hint="", category="tool_error")


def safe_argument_rejection(value: Any) -> Dict[str, str]:
    """Reduce rejection provenance to a fixed server code plus well-formed digests.

    Anything else (a free-form string, an unknown key, a malformed digest, an
    unlisted code) is dropped, so a field a provider or tool merely names
    ``argument_rejection`` cannot become correlation evidence. ``{}`` means the
    rejection carries no usable provenance.
    """

    if not isinstance(value, Mapping):
        return {}
    code = value.get("code")
    if not isinstance(code, str) or code not in ARGUMENT_REJECTION_CODES:
        return {}
    safe: Dict[str, str] = {"code": code}
    for key in _ARGUMENT_REJECTION_DIGEST_KEYS:
        digest = value.get(key)
        if isinstance(digest, str) and _ARGUMENT_REJECTION_DIGEST_RE.fullmatch(digest):
            safe[key] = digest
    return safe


def safe_authority_denial(value: Any) -> Dict[str, Any]:
    """Project framework authority evidence to a fixed, non-sensitive shape."""

    if not isinstance(value, Mapping):
        return {}
    code = value.get("code")
    tool = value.get("tool")
    layer = value.get("layer")
    capabilities = value.get("capability_families")
    if (
        not isinstance(code, str)
        or code not in AUTHORITY_DENIAL_CODES
        or not isinstance(tool, str)
        or not _AUTHORITY_IDENTIFIER_RE.fullmatch(tool)
        or not isinstance(layer, str)
        or layer not in AUTHORITY_DECISION_LAYERS
        or not isinstance(capabilities, (list, tuple, set, frozenset))
    ):
        return {}
    safe_capabilities = sorted(
        {
            item
            for item in capabilities
            if isinstance(item, str) and _AUTHORITY_IDENTIFIER_RE.fullmatch(item)
        }
    )[:8]
    if len(safe_capabilities) != len(capabilities):
        return {}
    return {
        "code": code,
        "tool": tool,
        "capability_families": safe_capabilities,
        "layer": layer,
    }


class ToolArgumentValidationError(ValueError):
    """Safe deterministic failure raised before a tool callable is invoked."""

    def __init__(
        self,
        tool_name: str,
        *,
        code: str,
        argument_names: Iterable[str] = (),
        accepted: Iterable[str] = (),
    ) -> None:
        self.tool_name = str(tool_name or "tool").strip() or "tool"
        self.code = str(code or "tool_argument_invalid").strip()
        self.argument_names = tuple(
            sorted(
                {
                    str(name or "").strip()
                    for name in argument_names
                    if str(name or "").strip()
                }
            )
        )
        # Schema-side facts only (parameter names and types from the tool
        # definition); never caller-supplied values.
        self.accepted = tuple(
            str(item) for item in accepted
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}\([a-z]+\)", str(item))
        )
        label = {
            "tool_argument_unknown": "unknown arguments",
            "tool_argument_conflict": "conflicting arguments",
            "tool_argument_missing": "missing arguments",
            "tool_argument_invalid": "invalid arguments",
        }.get(self.code, "invalid arguments")
        # Values and caller-controlled property names intentionally stay out
        # of exception text because provider/tool failures can reach logs.
        super().__init__(f"{self.tool_name}: {label}")

    def model_message(self) -> str:
        """Feedback for the calling model, which already knows its own call.

        Naming the offending argument and the accepted schema lets the model
        correct itself in the next call instead of repeating the mistake.
        Only identifier-shaped names are echoed; anything else is masked.
        """
        label = {
            "tool_argument_unknown": "unknown argument",
            "tool_argument_conflict": "conflicting arguments",
            "tool_argument_missing": "missing argument",
            "tool_argument_invalid": "invalid argument",
        }.get(self.code, "invalid argument")
        names = [
            name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) else "<invalid>"
            for name in self.argument_names
        ]
        message = f"{self.tool_name}: {label}"
        if names:
            message += " " + ", ".join(f"'{name}'" for name in names)
        if self.accepted:
            message += ". Accepted: " + ", ".join(self.accepted)
        return message


class AgentAuthorityDeniedError(PermissionError):
    """The central Agent authority guard refused one tool invocation.

    The message carries only fixed identifiers (the audit reason code and,
    when it is one, the resolver's first deny reason), so it can be shown to
    the model and persisted on the Job Attempt without free text.
    """

    def __init__(self, tool_name: str, decision: Any = None) -> None:
        self.tool_name = str(tool_name or "")
        code = str(getattr(decision, "reason_code", "") or "").strip()
        self.reason_code = code if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code) else "authority_denied"
        detail = str(getattr(decision, "reason", "") or "").strip()
        self.detail = detail if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", detail) and detail != self.reason_code else None
        self.decision_layer = str(getattr(decision, "decision_layer", "") or "") or None
        suffix = f"{self.reason_code}: {self.detail}" if self.detail else self.reason_code
        super().__init__(f"Agent authority denied tool {self.tool_name} ({suffix})")

    def to_record(self) -> Dict[str, Any]:
        return {"tool": self.tool_name, "reason_code": self.reason_code,
                **({"detail": self.detail} if self.detail else {}),
                **({"decision_layer": self.decision_layer} if self.decision_layer else {})}


class ToolPolicyDeniedError(Exception):
    """Execution policy refused a call before any side effect was started.

    The reason is policy-authored text (never tool output), so it may be shown
    to the model.  The router records the call with ``executed=False``.
    """

    def __init__(self, reason: str, *, code: str = "tool_policy_denied") -> None:
        self.reason = str(reason or "denied by task execution policy").strip()
        candidate = str(code or "").strip()
        self.code = candidate if re.fullmatch(r"[a-z][a-z0-9_]{2,63}", candidate) else "tool_policy_denied"
        super().__init__(self.reason)


@dataclass
class ToolDefinition:
    """バックエンド非依存のツール定義"""
    name: str
    description: str
    function: Callable
    parameters: List[ToolParam] = field(default_factory=list)
    is_async: bool = False
    risk: str = "low"
    side_effect: str = "none"
    requires_approval: bool = False
    timeout_seconds: Optional[float] = None
    supports_parallel: bool = True
    owner: str = "core"
    availability: Optional[Dict[str, Any]] = None
    argument_aliases: Dict[str, str] = field(default_factory=dict)
    hidden_argument_names: tuple[str, ...] = field(default_factory=tuple)
    execution_check: Optional[Callable[[], Optional[str]]] = field(
        default=None, repr=False, compare=False
    )
    _legacy_variadic_kwargs: bool = field(
        default=False,
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        """Populate a schema for legacy definitions that omit ``parameters``.

        Most tools are built through :func:`tool` and already carry an
        explicit schema.  A number of direct/third-party integrations still
        construct ``ToolDefinition`` with only a callable, however.  Keeping
        those definitions executable after argument validation means the
        closed-schema contract can be applied consistently without silently
        treating every argument as unknown. Variadic callables remain
        schema-less because their accepted keys cannot be represented as a
        closed JSON object. A legacy definition whose only keyword surface is
        ``**kwargs`` retains that historical open-key behavior; explicit or
        inferable schemas remain closed.

        """

        # An explicit schema is always authoritative, including when the
        # backing callable itself happens to accept **kwargs.
        if self.parameters or not callable(self.function):
            return
        try:
            signature = inspect.signature(self.function)
        except (TypeError, ValueError):
            return
        try:
            hints = get_type_hints(self.function)
        except Exception:  # noqa: BLE001 - annotations are advisory only
            hints = {}

        inferred: List[ToolParam] = []
        has_variadic_kwargs = False
        for name, parameter in signature.parameters.items():
            if name in {"self", "cls"}:
                continue
            if parameter.kind is inspect.Parameter.VAR_POSITIONAL:
                # Tool invocations are keyword mappings; *args contributes no
                # representable JSON-object properties.
                continue
            if parameter.kind is inspect.Parameter.VAR_KEYWORD:
                has_variadic_kwargs = True
                continue
            py_type = hints.get(name, str)
            json_type, is_optional = _resolve_type(py_type)
            has_default = parameter.default is not inspect.Parameter.empty
            inferred.append(
                ToolParam(
                    name=name,
                    type=json_type,
                    required=not (is_optional or has_default),
                    default=(parameter.default if has_default else None),
                    schema=_resolve_param_schema(py_type, json_type),
                )
            )
        self.parameters = inferred
        # Compatibility is intentionally limited to the otherwise
        # unrepresentable legacy shape ``ToolDefinition(function=fn)`` where
        # fn exposes no named keyword contract and accepts **kwargs. Mixed
        # ``named, **kwargs`` callables use the inferred named schema and stay
        # closed.
        self._legacy_variadic_kwargs = bool(
            has_variadic_kwargs and not inferred
        )

    def add_argument_alias(self, alias: str, canonical: str) -> None:
        """Add one explicitly supported compatibility alias.

        Aliases exist only at the tool boundary. The backing Python callable
        always receives the canonical key.
        """

        alias_name = str(alias or "").strip()
        canonical_name = str(canonical or "").strip()
        parameter_names = {param.name for param in self.parameters}
        if (
            not alias_name
            or not canonical_name
            or canonical_name not in parameter_names
            or alias_name in parameter_names
        ):
            raise ValueError(
                f"Invalid argument alias for {self.name}: "
                f"{alias_name or '<empty>'}->{canonical_name or '<empty>'}"
            )
        existing = self.argument_aliases.get(alias_name)
        if existing is not None and existing != canonical_name:
            raise ValueError(
                f"Conflicting argument alias for {self.name}: {alias_name}"
            )
        self.argument_aliases[alias_name] = canonical_name

    def normalize_arguments(
        self,
        arguments: Mapping[str, Any] | None,
    ) -> Dict[str, Any]:
        """Validate and canonicalize provider/model arguments.

        Unknown keys and conflicting aliases are rejected before the backing
        Python callable runs.
        """

        if arguments is None:
            raw: Dict[str, Any] = {}
        elif isinstance(arguments, Mapping):
            raw = dict(arguments)
        else:
            raise ToolArgumentValidationError(
                self.name,
                code="tool_argument_invalid",
            )

        if any(not isinstance(key, str) for key in raw):
            raise ToolArgumentValidationError(
                self.name,
                code="tool_argument_unknown",
                argument_names=("<non-string>",),
            )

        # There is no finite key set to validate for this narrow legacy shape.
        # Explicit and inferred schemas never enter this branch, so unknown-key
        # rejection remains authoritative everywhere a real schema exists.
        if self._legacy_variadic_kwargs:
            return raw

        canonical_names = {param.name for param in self.parameters}
        alias_names = set(self.argument_aliases)
        all_hidden_names = {
            str(name or "").strip()
            for name in self.hidden_argument_names
            if str(name or "").strip()
        }
        # Hidden arguments are consumed by a trusted boundary wrapper (for
        # example a TurnContext binder) and intentionally omitted from the
        # provider schema.  They still need to pass through this boundary so
        # the wrapper can validate/reject forged values itself.
        hidden_names = all_hidden_names - canonical_names - alias_names
        invalid_aliases = [
            alias
            for alias, canonical in self.argument_aliases.items()
            if canonical not in canonical_names or alias in canonical_names
        ]
        if invalid_aliases:
            raise ToolArgumentValidationError(
                self.name,
                code="tool_argument_invalid",
                argument_names=invalid_aliases,
            accepted=self._accepted_arguments(),
            )

        unknown = sorted(set(raw) - canonical_names - alias_names - hidden_names)
        if unknown:
            raise ToolArgumentValidationError(
                self.name,
                code="tool_argument_unknown",
                argument_names=unknown,
            accepted=self._accepted_arguments(),
            )

        normalized = dict(raw)
        for alias, canonical in sorted(self.argument_aliases.items()):
            if alias not in normalized:
                continue
            alias_value = normalized.pop(alias)
            if canonical in normalized:
                canonical_value = normalized[canonical]
                same_value = canonical_value == alias_value
                if isinstance(canonical_value, str) and isinstance(
                    alias_value,
                    str,
                ):
                    same_value = canonical_value.strip() == alias_value.strip()
                if not same_value:
                    raise ToolArgumentValidationError(
                        self.name,
                        code="tool_argument_conflict",
                        argument_names=(canonical, alias),
                    accepted=self._accepted_arguments(),
                    )
                continue
            normalized[canonical] = alias_value

        missing = [
            param.name
            for param in self.parameters
            if param.required
            and param.name not in normalized
            and param.name not in all_hidden_names
        ]
        if missing:
            raise ToolArgumentValidationError(
                self.name,
                code="tool_argument_missing",
                argument_names=missing,
            accepted=self._accepted_arguments(),
            )
        for param in self.parameters:
            if param.type == "boolean" and param.name in normalized:
                normalized[param.name] = coerce_boolean_argument(
                    self.name, param.name, normalized[param.name]
                )
        return normalized

    def _accepted_arguments(self) -> tuple[str, ...]:
        hidden = {
            str(name or "").strip()
            for name in self.hidden_argument_names
            if str(name or "").strip()
        }
        return tuple(
            f"{param.name}({param.type})"
            for param in self.parameters
            if param.name not in hidden
        )

    def to_json_schema(self) -> Dict[str, Any]:
        """標準 JSON Schema フォーマットでパラメータ定義を返す"""
        properties: Dict[str, Any] = {}
        required: List[str] = []
        hidden_names = {
            str(name or "").strip()
            for name in self.hidden_argument_names
            if str(name or "").strip()
        }
        for p in self.parameters:
            # Hidden arguments are trusted server-side inputs.  They remain
            # accepted by ``normalize_arguments`` for the wrapper boundary,
            # but must never be advertised to a model/provider schema.
            if p.name in hidden_names:
                continue
            prop: Dict[str, Any] = deepcopy(p.schema) if p.schema else {"type": p.type}
            prop.setdefault("type", p.type)
            if p.description:
                prop.setdefault("description", p.description)
            if p.enum and "enum" not in prop:
                prop["enum"] = p.enum
            properties[p.name] = prop
            if p.required:
                required.append(p.name)

        for alias, canonical in sorted(self.argument_aliases.items()):
            canonical_schema = properties.get(canonical)
            if canonical_schema is None:
                continue
            alias_schema = deepcopy(canonical_schema)
            existing_description = str(
                alias_schema.get("description") or ""
            ).strip()
            compatibility_note = (
                f"Compatibility alias for `{canonical}`. Prefer `{canonical}`."
            )
            alias_schema["description"] = (
                f"{existing_description} {compatibility_note}".strip()
            )
            properties[alias] = alias_schema

        return {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": bool(self._legacy_variadic_kwargs),
        }

    def execute(self, **kwargs) -> Any:
        """ツールを実行（全バックエンドで共通）"""
        if self.name == "execute_command":
            from ..services.shared_resources.command import execute_command_sync
            return execute_command_sync(self, kwargs)
        self._check_execution()
        normalized = self.normalize_arguments(kwargs)
        from ..services.agent_authority_guard import authorized_tool_turn, guard_agent_tool_call_sync
        from ..services.turn_context import get_turn_context

        authority = guard_agent_tool_call_sync(
            self.name,
            normalized,
            tool_definition=self,
            config=get_turn_context().agent_execution_config,
        )
        if not authority.allowed:
            raise AgentAuthorityDeniedError(self.name, authority)
        # Run with what the guard authorized: a Project given by name is passed as the Project id the guard resolved
        # and authorized, so the tool never resolves the name again.  ``authority`` is always the guard's
        # ``AgentToolAuthorityDecision`` (``resolved_arguments`` is one of its fields); a result without it is not a
        # guard decision, and reading it here fails closed -- the tool does not run, the name is never passed through.
        normalized = {**normalized, **dict(authority.resolved_arguments)}

        from ..llm.run_tool_guidance import after_tool

        def invoke() -> Any:
            result = self.function(**normalized)
            if asyncio.iscoroutine(result):
                # 非同期関数の場合、イベントループで実行
                try:
                    asyncio.get_running_loop()
                    from ..services.tool_mutation_resource_guard import (
                        sync_lease_context_active,
                    )

                    # A resource-lease bridge owns the current event loop;
                    # return the coroutine so that bridge can await it on the
                    # same loop and preserve loop-bound callbacks.
                    if sync_lease_context_active():
                        return result
                    import concurrent.futures

                    # ``asyncio.run`` in a fresh worker thread would otherwise
                    # start with an empty ContextVar context.  Tool execution
                    # is still part of the same logical turn, so copy the
                    # current context (including TurnContext/task/reference
                    # scope) into that thread before driving the coroutine.
                    current_context = contextvars.copy_context()
                    with concurrent.futures.ThreadPoolExecutor() as pool:
                        future = pool.submit(current_context.run, asyncio.run, result)
                        return future.result()
                except RuntimeError:
                    return asyncio.run(result)
            return result

        from ..services.tool_mutation_resource_guard import (
            execute_with_mutation_resource_lease_sync,
        )

        try:
            with authorized_tool_turn(authority):
                result = execute_with_mutation_resource_lease_sync(
                    self, normalized, invoke, context=get_turn_context(),
                )
        except Exception:
            after_tool(self.name, normalized, None, succeeded=False, side_effect=self.side_effect)
            raise
        if inspect.isawaitable(result):
            async def finish() -> Any:
                try:
                    with authorized_tool_turn(authority):
                        resolved = await result
                except Exception:
                    after_tool(self.name, normalized, None, succeeded=False, side_effect=self.side_effect)
                    raise
                return after_tool(self.name, normalized, resolved, succeeded=True, side_effect=self.side_effect)
            return finish()
        return after_tool(self.name, normalized, result, succeeded=True, side_effect=self.side_effect)

    async def execute_async(self, **kwargs) -> Any:
        """ツールを非同期実行

        同期ツールは必ずワーカースレッドへ逃がす。イベントループ上で直接呼ぶと、
        重いコマンドやユーザー承認待ちの間ループ全体が停止し、SSE配信も
        承認応答の受信も止まって実質フリーズする。
        """
        self._check_execution()
        normalized = self.normalize_arguments(kwargs)
        from ..services.agent_authority_guard import authorized_tool_turn, guard_agent_tool_call_async

        from ..services.turn_context import get_turn_context

        authority = await guard_agent_tool_call_async(
            self.name,
            normalized,
            tool_definition=self,
            config=get_turn_context().agent_execution_config,
        )
        if not authority.allowed:
            raise AgentAuthorityDeniedError(self.name, authority)
        # Run with what the guard authorized: a Project given by name is passed as the Project id the guard resolved
        # and authorized, so the tool never resolves the name again.  ``authority`` is always the guard's
        # ``AgentToolAuthorityDecision`` (``resolved_arguments`` is one of its fields); a result without it is not a
        # guard decision, and reading it here fails closed -- the tool does not run, the name is never passed through.
        normalized = {**normalized, **dict(authority.resolved_arguments)}

        from ..llm.run_tool_guidance import after_tool

        from ..services.shared_resources.command import (
            execute_command_resource, plan_tool_command, run_device_session,
        )
        plan, plans, session, authorized_commands = await plan_tool_command(self, normalized)
        async def invoke() -> Any:
            if self.is_async or inspect.iscoroutinefunction(self.function):
                return await self._await_with_timeout(self.function(**normalized))
            if plan is None:
                return await self._await_with_timeout(
                    asyncio.to_thread(lambda: self.function(**normalized))
                )
            async def run_sync():
                worker = asyncio.create_task(asyncio.to_thread(lambda: self.function(**normalized)))
                try:
                    return await asyncio.shield(worker)
                except asyncio.CancelledError:
                    # The thread may still own a child process. Keep its resource
                    # section alive until the executor has observed completion.
                    await worker
                    raise
            return await self._await_with_timeout(run_sync())

        from ..services.tool_mutation_resource_guard import (
            execute_with_mutation_resource_lease,
        )

        try:
            async def guarded_invoke():
                with authorized_tool_turn(authority):
                    return await execute_with_mutation_resource_lease(
                        self, normalized, invoke, context=get_turn_context(),
                    )

            async def run_session():
                return await run_device_session(normalized, authorized_commands, plans, guarded_invoke)

            result = await execute_command_resource(
                plan, run_session if session else guarded_invoke, get_turn_context(),
                plans=plans, session=session,
            )
        except Exception:
            after_tool(self.name, normalized, None, succeeded=False, side_effect=self.side_effect)
            raise
        return after_tool(self.name, normalized, result, succeeded=True, side_effect=self.side_effect)

    def _check_execution(self) -> None:
        """Recheck server-owned availability even for a retained definition."""
        # A retained definition or a deferred pack may be invoked without
        # passing through the normal schema/execution router.  Enforce the
        # consulting Chat boundary here too, before invoking its callable.
        from ..llm.tool_policy import consulting_chat_tool_allowed, get_current_agent_tool_scope
        scope = get_current_agent_tool_scope()
        if isinstance(scope, dict) and scope.get("consulting_chat") and not consulting_chat_tool_allowed(self.name, self):
            raise PermissionError("この会話ではこのツールを使えません。作業は担当へ委任してください")
        if self.execution_check is not None:
            reason = self.execution_check()
            if reason:
                raise PermissionError(f"Tool disabled: {self.name}: {reason}")

    async def _await_with_timeout(self, awaitable: Any) -> Any:
        """timeout_seconds が設定されていれば外側からも打ち切る。"""
        if asyncio.iscoroutine(awaitable) or asyncio.isfuture(awaitable):
            if self.timeout_seconds and self.timeout_seconds > 0:
                return await asyncio.wait_for(awaitable, timeout=self.timeout_seconds)
            return await awaitable
        return awaitable


# Python型 → JSON Schema型のマッピング
_TYPE_MAP: Dict[type, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}


def _is_union(py_type: Any) -> bool:
    """``Optional[X]`` と PEP 604 の ``X | None`` を同じ Union として扱う。

    ``list[str] | None`` の origin は ``typing.Union`` ではなく
    ``types.UnionType`` になる。ここを見落とすと配列/辞書引数が string として
    モデルへ公開され、``targets="docs,conversation"`` のような文字列が届く。
    """
    return get_origin(py_type) in (Union, UnionType)


def _union_members(py_type: Any) -> tuple[list[Any], bool]:
    args = get_args(py_type)
    non_none = [a for a in args if a is not type(None)]
    return non_none, len(non_none) != len(args)


def _resolve_type(py_type: Any) -> tuple:
    """Python型からJSON Schema型と optional フラグを解決する"""
    origin = get_origin(py_type)

    # Optional[X] = Union[X, None] / X | None の処理
    if _is_union(py_type):
        non_none, has_none = _union_members(py_type)
        if len(non_none) == 1:
            inner_type, _ = _resolve_type(non_none[0])
            return inner_type, has_none
        return "string", has_none

    # List[str] / Dict[str, Any] のような generic alias は origin で判定する。
    # ここを素の _TYPE_MAP 参照にすると list 系が全て "string" に落ち、
    # モデルが配列引数を文字列で送って必ず0件になる。
    if origin is not None:
        return _TYPE_MAP.get(origin, "string"), False

    return _TYPE_MAP.get(py_type, "string"), False


def _resolve_param_schema(py_type: Any, json_type: str) -> Optional[Dict[str, Any]]:
    """配列パラメータに items を付けて、要素型までモデルへ伝える。"""
    if json_type != "array":
        return None

    target = py_type
    if _is_union(target):
        non_none, _ = _union_members(target)
        if len(non_none) == 1:
            target = non_none[0]

    item_args = get_args(target)
    item_type = "string"
    if item_args:
        item_type = _TYPE_MAP.get(get_origin(item_args[0]) or item_args[0], "string")
    return {"type": "array", "items": {"type": item_type}}


def _extract_param_descriptions(docstring: str) -> Dict[str, str]:
    """docstring の Args セクションからパラメータの説明を抽出する"""
    descriptions: Dict[str, str] = {}
    if not docstring:
        return descriptions

    in_args = False
    for line in docstring.split("\n"):
        stripped = line.strip()
        if stripped.lower().startswith("args:"):
            in_args = True
            continue
        if in_args:
            if stripped.lower().startswith("returns:") or stripped.lower().startswith("raises:"):
                break
            if ":" in stripped and not stripped.startswith("-"):
                # "param_name: description" or "param_name (type): description"
                param_part, _, desc = stripped.partition(":")
                param_name = param_part.strip().split("(")[0].strip().split(" ")[0].strip()
                if param_name:
                    descriptions[param_name] = desc.strip()
            elif stripped.startswith("-"):
                # "- param_name: description"
                content = stripped.lstrip("- ")
                if ":" in content:
                    param_part, _, desc = content.partition(":")
                    param_name = param_part.strip().split("(")[0].strip().split(" ")[0].strip()
                    if param_name:
                        descriptions[param_name] = desc.strip()

    return descriptions


def _extract_description(docstring: str) -> str:
    """docstring から関数の説明（Args セクションより前）を抽出する"""
    if not docstring:
        return ""
    lines = []
    for line in docstring.split("\n"):
        stripped = line.strip()
        if stripped.lower().startswith("args:"):
            break
        lines.append(stripped)
    return " ".join(line for line in lines if line).strip()


def tool(fn: Callable) -> "ToolDefinition":
    """@tool デコレータ — 関数から ToolDefinition を自動生成する

    type hints と docstring からパラメータ情報を自動抽出。

    Usage::

        @tool
        def get_current_time() -> str:
            \"\"\"現在時刻を取得する\"\"\"
            ...
    """
    if isinstance(fn, ToolDefinition):
        return fn
    if not callable(fn):
        raise TypeError(f"@tool expects a callable, got {type(fn)}")

    sig = inspect.signature(fn)
    hints = get_type_hints(fn)
    raw_doc = inspect.getdoc(fn) or ""
    param_docs = _extract_param_descriptions(raw_doc)
    description = _extract_description(raw_doc) or fn.__name__

    params: List[ToolParam] = []
    for name, param in sig.parameters.items():
        if name in ("self", "cls"):
            continue

        py_type = hints.get(name, str)
        json_type, is_optional = _resolve_type(py_type)
        has_default = param.default is not inspect.Parameter.empty

        params.append(
            ToolParam(
                name=name,
                type=json_type,
                description=param_docs.get(name, ""),
                required=not (is_optional or has_default),
                default=param.default if has_default else None,
                schema=_resolve_param_schema(py_type, json_type),
            )
        )

    return ToolDefinition(
        name=fn.__name__,
        description=description,
        function=fn,
        parameters=params,
        is_async=inspect.iscoroutinefunction(fn),
    )


def ensure_tool_definition(value: Any) -> ToolDefinition:
    """関数または ToolDefinition を ToolDefinition に正規化する。"""
    if isinstance(value, ToolDefinition):
        return value
    if callable(value):
        return tool(value)
    raise TypeError(f"Expected ToolDefinition or callable, got {type(value)}")


def ensure_tool_definitions(values: Iterable[Any]) -> List[ToolDefinition]:
    """複数ツールを ToolDefinition リストへ正規化する。"""
    return [ensure_tool_definition(value) for value in values]
