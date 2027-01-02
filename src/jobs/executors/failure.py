from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from src.services.outbound_privacy_service import PrivacyError

from ..types import FailureClass, SideEffects


# edition:personal begin free-team
# FreeTeamUnavailableError means "this free route cannot safely reserve a
# candidate right now".  It is a route-level condition, never a defect of the
# Step itself, so it must not stop the Step as PERMANENT: the next planned
# route (Free Team pool -> subscription CLI -> ...) takes over, and only a
# fully exhausted plan waits for a human / the quota reset.
# edition:personal end free-team
# edition:personal begin free-team
_FREE_TEAM_BASE = 'FreeTeamUnavailableError'
# edition:personal end free-team
# edition:personal begin free-team
_FREE_TEAM_QUOTA_TYPES = frozenset({'FreeTeamQuotaExhausted', 'FreeTeamCreditAdmissionWait', 'ComplimentaryImageBudgetInsufficient',
                                    'ComplimentaryImageCostExceeded'})
# edition:personal end free-team
# edition:personal begin free-team
_FREE_TEAM_QUOTA_REASONS = ('budget_insufficient', 'quota_exhausted', 'quota_changed_after_provider_attempt',
                            'budget_exceeded', 'openai_provider_blocked:', '利用可能枠がありません',
                            'budget_exhausted', 'balance_exhausted', 'external_limit_exhausted',
                            'request_exceeds_allowance', 'effective_cap_exhausted', 'grant_expired', 'grant_exhausted')
# edition:personal end free-team


# edition:personal begin free-team
def is_free_team_unavailable(error: Any) -> bool:
    return isinstance(error, BaseException) and any(cls.__name__ == _FREE_TEAM_BASE for cls in type(error).__mro__)
# edition:personal end free-team


def is_edge_bridge_error(error: Any) -> bool:
    return isinstance(error, BaseException) and any(cls.__name__ == 'EdgeBridgeError' for cls in type(error).__mro__)


def edge_bridge_code(error: Any) -> str:
    text = ' '.join(str(error).split())
    return '' if 'http' in text.casefold() else text[:120]


# edition:personal begin free-team
def _free_team_failure_class(error: Any) -> FailureClass | None:
    if not is_free_team_unavailable(error):
        return None
    names = {cls.__name__ for cls in type(error).__mro__}
    reason = str(error or '').casefold()
    if reason == "request_budget_insufficient":
        return FailureClass.UNAVAILABLE
    if names & _FREE_TEAM_QUOTA_TYPES or any(marker in reason for marker in _FREE_TEAM_QUOTA_REASONS):
        return FailureClass.QUOTA_EXHAUSTED
    if 'FreeTeamCooldownWait' in names:
        return FailureClass.RATE_LIMITED
    return FailureClass.UNAVAILABLE
# edition:personal end free-team


# edition:personal begin free-team
def _hiapi_rejected_format(error: Any) -> bool:
    if getattr(error, "status_code", None) != 400:
        return False
    from openai import BadRequestError

    if not isinstance(error, BadRequestError) or error.code != "invalid_request" or error.type != "hiapi_error":
        return False
    body = error.body
    if not isinstance(body, Mapping) or body.get("param"):
        return False
    return bool(re.fullmatch(
        r"The request is incomplete or incorrectly formatted\."
        r"(?: Please check it and try again\. If the issue persists, contact support with request ID: [A-Za-z0-9_-]+)?",
        str(body.get("message") or ""),
    ))
# edition:personal end free-team


#: Model-level cooldowns named by a free provider's own refusal (seconds; route holds read
#: ``retry_after_seconds``). A DEGRADED NVCF function stayed down for hours on 2026-12-15..21.
NIM_DEGRADED_COOLDOWN_SECONDS = 600
NIM_WITHDRAWN_COOLDOWN_SECONDS = 3600


def provider_refusal_failure(error: Any, provider: str | None, *, now: datetime | None = None):
    """Recognize explicit provider-specific refusals without persisting raw bodies.

    A Cloudflare daily allowance is shared by the account, while a degraded
    NVIDIA function is an unavailable model, not a permanently failed task.
    """
    # edition:personal begin free-team
    from src.services.provider_failure_metadata import _error_mapping, _status

    status = _status(error) if isinstance(error, BaseException) else None
    body = _error_mapping(getattr(error, "body", None))
    if provider == "cloudflare" and status == 429:
        errors = body.get("errors")
        if isinstance(errors, list) and any(
            isinstance(item, Mapping) and (
                item.get("code") == 3036 or
                (item.get("code") == 4006 and
                 "used up your daily free allocation" in str(item.get("message") or "").casefold())
            ) for item in errors
        ):
            current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            reset = current.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            return (FailureClass.QUOTA_EXHAUSTED,
                    "Cloudflare Workers AI の日次無料枠（10,000 Neurons）を使い切りました。",
                    {"quota_reset_at": reset.isoformat()})
    if provider == "nvidia-nim" and status == 400:
        detail = body.get("detail")
        if isinstance(detail, str) and re.fullmatch(
            r"Function id '[0-9a-fA-F-]{36}'(?:,? version id '[0-9a-fA-F-]{36}')?: "
            r"DEGRADED function cannot be invoked\.?", detail.strip()
        ):
            # An NVCF outage of this function: cool this model down at once and
            # let the next candidate (another NIM model included) take the Step.
            return (FailureClass.UNAVAILABLE, "NVIDIA NIM の対象モデルは提供元で稼働障害中です。",
                    {"retry_after_seconds": NIM_DEGRADED_COOLDOWN_SECONDS})
    if provider == "nvidia-nim" and status in (404, 410):
        # A retired or withdrawn model of the account; the other models stay usable.
        return (FailureClass.UNAVAILABLE, "NVIDIA NIM の対象モデルは提供を終了したか、現在提供されていません。",
                {"retry_after_seconds": NIM_WITHDRAWN_COOLDOWN_SECONDS})
    # edition:personal end free-team
    return None


def failure_message(error: Any, failure_class: FailureClass) -> str:
    """The Attempt's error text: a readable reason for known route conditions.

    The text is shown to the human when every route is exhausted, so a bare
    exception class name is not enough there.
    """
    from src.llm.generation_error import ModelOutputIncompleteError
    if isinstance(error, ModelOutputIncompleteError):
        if error.reason in {"length", "max_output_tokens"}:
            return "モデルの出力がトークン上限に達して途中終了しました。"
        # edition:personal begin free-team
        if error.reason == "free_cloud_native_model_substituted":
            return "無料経路が指定とは異なるモデルで応答したため、この応答のツール操作は実行していません。"
        # edition:personal end free-team
        if error.reason == "empty_output":
            return "モデルが回答本文を返しませんでした。"
        return "モデルの出力が不完全でした。"
    if is_edge_bridge_error(error):
        code = edge_bridge_code(error)
        return f'ブラウザー連携を利用できません（{code}）' if code else 'ブラウザー連携を利用できません'
    # edition:personal begin free-team
    if failure_class == FailureClass.UNAVAILABLE and _hiapi_rejected_format(error):
        return "HiAPI がリクエスト形式を受け付けませんでした（HTTP 400）。"
    # edition:personal end free-team
    # edition:personal begin free-team
    if not is_free_team_unavailable(error):
        return type(error).__name__
    code = ' '.join(str(error or '').split())[:120]
    suffix = f'（{code}）' if code else ''
    if code == 'request_budget_insufficient':
        return f'今回のリクエストを残りの無料枠内で予約できません{suffix}'
    if failure_class == FailureClass.QUOTA_EXHAUSTED:
        return f'無料枠の上限に達しています{suffix}'
    if failure_class == FailureClass.RATE_LIMITED:
        return f'無料枠の候補が再試行待ちです{suffix}'
    return f'無料枠の経路を現在利用できません{suffix}'
    # edition:personal end free-team
    return type(error).__name__


def quota_evidence(error: Any, failure_class: FailureClass, now: datetime | None = None) -> dict[str, Any]:
    """The quota reset time, when the error (or the shared daily quota) tells it."""
    # edition:personal begin free-team
    # ``FreeTeamQuotaExhausted`` carries ``reset_at`` (UTC, naive).  The shared
    # OpenAI daily budget ("budget_insufficient") resets at the next 00:00 UTC.
    if failure_class != FailureClass.QUOTA_EXHAUSTED or not is_free_team_unavailable(error):
        return {}
    from src.services.free_team_service import FreeTeamCreditAdmissionWait
    if isinstance(error, FreeTeamCreditAdmissionWait):
        return {"credit_admission_wait": {"profile": error.profile_id, "minimum_usd": str(error.minimum_usd)}}
    reason = str(error or '').casefold()
    if reason.startswith('openai_provider_blocked:'):
        # The provider circuit is raised only from a verified OpenAI
        # organization/project quota rejection. It applies to every OpenAI
        # model, not just the current model's quota pool.
        return {'provider_quota_blocked': 'openai'}
    reset_at = getattr(error, 'reset_at', None)
    if isinstance(reset_at, datetime):
        moment = reset_at if reset_at.tzinfo else reset_at.replace(tzinfo=timezone.utc)
    elif reason == 'budget_insufficient':
        current = now or datetime.now(timezone.utc)
        moment = datetime(current.year, current.month, current.day, tzinfo=timezone.utc) + timedelta(days=1)
    else:
        return {}
    return {'quota_reset_at': moment.astimezone(timezone.utc).isoformat()}
    # edition:personal end free-team
    return {}


_CLI_FAILURE_EVENTS = frozenset({"error", "failed", "failure", "turn_failed", "turn_failure", "result_failed",
                                 "turn_cancelled", "turn_canceled", "cancelled", "canceled"})
_CLI_TERMINAL_EVENTS = frozenset({"result", "turn_completed", "session_completed", "run_completed"})
_CLI_FAILURE_STATES = frozenset({"error", "invalid", "failed", "failure", "cancelled", "canceled", "interrupted"})


def _cli_event_name(value: Any) -> str:
    return str(value or "").strip().lower().replace(".", "_").replace("-", "_")


def cli_terminal_diagnostic(raw: str) -> str:
    """Extract process diagnostics without classifying intermediate tool or assistant text."""
    plain: list[str] = []
    terminal_failure = ""
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (TypeError, ValueError):
            plain.append(line)
            continue
        if not isinstance(event, Mapping):
            continue
        payload = next((event[key] for key in ("data", "event", "update", "params")
                        if isinstance(event.get(key), Mapping)), event)
        if isinstance(payload.get("update"), Mapping):
            payload = payload["update"]
        result_value = payload.get("result")
        result = result_value if isinstance(result_value, Mapping) else payload
        sources = (event, payload, result)
        items = (source[key] for source in sources for key in ("item", "message")
                 if isinstance(source.get(key), Mapping))
        if any(
            source.get("tool") or source.get("tool_call_id") or source.get("tool_use_id")
            or _cli_event_name(source.get("role")) in {"tool", "function"}
            or _cli_event_name(source.get("type")).startswith(("tool_", "command_", "mcp_tool_", "assistant_"))
            or _cli_event_name(source.get("type")) in {"shell", "assistant", "agent_message"}
            for source in (*sources, *items)
        ):
            continue
        kinds = [_cli_event_name(name) for name in (event.get("type"), payload.get("type"), payload.get("event"),
                                                       payload.get("sessionUpdate"), event.get("method")) if isinstance(name, str)]
        kind = next((name for name in kinds if name in _CLI_FAILURE_EVENTS | _CLI_TERMINAL_EVENTS), "")
        if kinds and not kind:
            continue
        statuses = [source.get(key) for source in sources
                    for key in ("status", "status_code", "http_status", "httpStatus", "api_error_status")
                    if source.get(key) is not None]
        http_statuses = [value for value in statuses if re.fullmatch(r"[45][0-9]{2}", str(value))]
        failed = (kind in _CLI_FAILURE_EVENTS or bool(http_statuses)
                  or any(_cli_event_name(status) in _CLI_FAILURE_STATES for status in statuses)
                  or any(source.get("is_error") is True or bool(source.get("error"))
                         or _cli_event_name(source.get("subtype")) in _CLI_FAILURE_STATES for source in sources))
        if not failed:
            if kind in _CLI_TERMINAL_EVENTS:
                terminal_failure = ""
            continue

        detail = [f"HTTP {value}" for value in http_statuses]
        for source in sources:
            error = source.get("error")
            fields = (source, error) if isinstance(error, Mapping) else (source,)
            if isinstance(error, Mapping) and isinstance(error.get("type"), str):
                detail.append(error["type"])
            for field in fields:
                detail.extend(str(field[key]) for key in ("code", "api_error_type", "error_code", "message", "error")
                              if isinstance(field.get(key), (str, int)) and field[key])
                for key in ("reset_at", "quota_reset_at"):
                    if isinstance(field.get(key), str) and field[key]:
                        detail.append(f"resets at {field[key]}")
        # Claude places the upstream failure description in result only on an explicit error.
        if isinstance(result_value, str) and (kind == "result" and payload.get("is_error") is True):
            detail.append(result_value)
        terminal_failure = " ".join(dict.fromkeys(detail)) or kind or "CLI process reported a failure"
    return terminal_failure or "\n".join(plain).strip()


#: Lower-cased markers of an expired / missing sign-in in a CLI's output (never matched against a model's answer).
AUTHENTICATION_MARKERS = ('authentication_failed', 'authentication_error', 'failed to authenticate',
                          'oauth session expired', 'could not be refreshed', 'not logged in', 'please run /login')

#: Lower-cased markers of quota / credit exhaustion in a provider error message.
QUOTA_MARKERS = ('insufficient_quota', 'credit_balance_exhausted', 'quota_exceeded',
                 'individual quota reached', 'quota reached', 'session limit',
                 'usage_limit', 'usage limit', 'hit your usage limit', 'limit reached',
                 'pool exhausted', 'pool_exhausted', 'balance exhausted', 'payment required',
                 'budget_insufficient', '利用可能枠がありません', '利用上限', '利用枠を使い切りました',
                 'credit balance is too low')

def classify_failure(error: Any = None, *, status_code: int | None = None, first_request_provider: str | None = None,
                     side_effects: SideEffects = SideEffects.NONE, handoff_with_effects: bool = False) -> FailureClass:
    current = error
    seen = set()
    pooled_class = None
    while isinstance(current, BaseException) and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, PrivacyError):
            return FailureClass.PERMANENT
        # edition:personal begin free-team
        if pooled_class is None:
            pooled_class = _free_team_failure_class(current)
        # edition:personal end free-team
        current = current.__cause__ or current.__context__
    if is_edge_bridge_error(error):
        return FailureClass.UNAVAILABLE
    if pooled_class is not None:
        return pooled_class
    text = str(error or '').casefold()
    response = getattr(error, 'response', None)
    status = status_code or getattr(error, 'status_code', None) or getattr(response, 'status_code', None)
    if status is None:
        match = re.search(r'\b(?:http(?:/\d(?:\.\d)?)?|status(?:_code)?)\s*[:=]?\s*(402|429|5\d\d)\b', text)
        if match:
            status = int(match.group(1))
    # edition:personal begin free-team
    if status == 400 and first_request_provider == "hiapi" and side_effects == SideEffects.NONE and _hiapi_rejected_format(error):
        return FailureClass.UNAVAILABLE
    # edition:personal end free-team
    if status in (401, 403):
        from openai import AuthenticationError, PermissionDeniedError

        # The SDK also uses PermissionDeniedError for generic 403 responses.
        # Only explicit credential codes indicate an expired or unusable login;
        # v2 can carry confirmed and uncertain effects to another model.
        if ((status == 401 and isinstance(error, AuthenticationError) and error.code == 'invalid_api_key')
                or (status == 403 and isinstance(error, PermissionDeniedError) and error.code == 'insufficient_permissions')):
            return (FailureClass.AUTHENTICATION if side_effects == SideEffects.NONE or handoff_with_effects
                    else FailureClass.PERMANENT)
    elif any(marker in text for marker in AUTHENTICATION_MARKERS):
        # A CLI whose sign-in expired reports it in its output; it is not a quota, a timeout or a plain failure.
        return FailureClass.AUTHENTICATION
    kind = ''
    if isinstance(error, BaseException):
        from src.llm.generation_error import classify_generation_error
        kind = classify_generation_error(error).kind
    shared_quota_exhausted = False
    # edition:personal begin free-team
    shared_quota_exhausted = type(error).__name__ == 'FreeTeamQuotaExhausted'
    # edition:personal end free-team
    if isinstance(status, int) and status >= 500 and not shared_quota_exhausted:
        return FailureClass.UNAVAILABLE
    if (status == 402 or kind == 'insufficient_quota' or shared_quota_exhausted
            or ('resource_exhausted' in text and 'quota' in text)
            or any(x in text for x in QUOTA_MARKERS)):
        return FailureClass.QUOTA_EXHAUSTED
    if status == 400 and first_request_provider == "anthropic" and side_effects == SideEffects.NONE:
        # The Claude API route goes through Anthropic's OpenAI-compatible endpoint, which answers an
        # unsupported request shape with a 400. Before anything was done, the next route takes the step.
        return FailureClass.UNAVAILABLE
    if isinstance(error, TimeoutError) or kind == 'timeout' or 'timed out' in text or 'timeout' in text:
        return FailureClass.TIMEOUT_PRE_EFFECT if side_effects == SideEffects.NONE else FailureClass.TIMEOUT
    if status == 429 or kind == 'rate_limit' or 'rate limit' in text:
        return FailureClass.RATE_LIMITED
    if (isinstance(error, (ConnectionError, FileNotFoundError)) or kind in {'connection', 'server_error', 'model_not_found', 'llm_not_configured'}
            or (isinstance(status, int) and status >= 500)
            or any(x in text for x in ('model not found', 'connection refused', 'executable not found', 'no such file'))):
        return FailureClass.UNAVAILABLE
    from src.llm.agent_run_budget import AgentRunBudgetStop
    if isinstance(error, AgentRunBudgetStop):
        # A legacy chat budget may still stop a provider turn. It is not a
        # permanent failure of the Job; preserve receipts and try another route.
        return FailureClass.UNAVAILABLE
    # A truncated or empty model body (for example a reasoning model that
    # spent its output budget) is an invalid output: retry / fall back.
    if kind in {'empty_response', 'output_incomplete'} or type(error).__name__ == 'ModelOutputIncompleteError':
        return FailureClass.INVALID_OUTPUT
    return FailureClass.PERMANENT
