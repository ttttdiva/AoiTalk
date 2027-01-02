from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import httpx
from openai import APIConnectionError, APIError, APIStatusError

from ..services.agent_route_fallback_policy import RoutePreflightFailure
from ..services.provider_failure_metadata import extract_provider_failure


@dataclass
class FrozenTransportAttempt:
    requests: int = 0
    chat: bool = False
    side_effect_started: bool = False
    response_completed: bool = False

    def permits_preflight_fallback(self) -> bool:
        return self.requests <= 1 and not (self.response_completed or self.side_effect_started)


# Only explicitly read-only calls may be replayed when a later Chat model
# request fails. Unknown tools and all mutations fail closed.
_CHAT_REPLAYABLE_TOOLS = frozenset({
    'read_file', 'list_directory',
    'search_files', 'bm25_search', 'search_workspace', 'get_repo_map', 'get_repo_tree',
    'repo_map', 'get_workspace_file_info', 'list_workspace_tree', 'list_user_files',
    'get_user_file_info', 'web_search', 'search_web',
    # edition:personal begin sns
    'x_search', 'grok_x_search',
    # edition:personal end sns
    'knowledge_search', 'knowledge_query', 'knowledge_read', 'knowledge_status',
    'media_search', 'media_read', 'chat_search_sources', 'search_past_chats',
    'list_chat_sessions', 'read_chat_session', 'semantic_memory_search',
    'inbox_search_items', 'docs_search', 'docs_read', 'docs_query', 'docs_overview',
    'get_project_context', 'list_projects', 'list_project_information',
    'list_project_tasks_changed_since', 'list_tasks', 'search_task_candidates',
    'get_task', 'list_calendar', 'get_time_report', 'get_project_issues',
    'get_project_progress', 'get_upcoming_wbs_tasks', 'summarize_project_requests',
    'list_record_tables', 'memory_search', 'memory_get', 'memory_explain',
    'calculate', 'get_current_time', 'get_weather', 'get_weather_info', 'agent_activity',
})


def note_tool_start(name: str, definition: object | None) -> None:
    """Mark before dispatch, including failed or cancelled mutations."""
    attempt = current_frozen_transport()
    if attempt is None or not attempt.chat:
        return
    effect = str(getattr(definition, 'side_effect', '') or '').strip().casefold()
    if str(name or '').strip().casefold() not in _CHAT_REPLAYABLE_TOOLS or effect != 'none':
        attempt.side_effect_started = True


_current_attempt: ContextVar[FrozenTransportAttempt | None] = ContextVar(
    "frozen_candidate_transport_attempt", default=None
)


@contextmanager
def frozen_candidate_transport(*, chat: bool = False):
    """Restrict retries and classification to one frozen candidate attempt."""
    state = FrozenTransportAttempt(chat=chat)
    token = _current_attempt.set(state)
    try:
        yield state
    finally:
        _current_attempt.reset(token)


def current_frozen_transport() -> FrozenTransportAttempt | None:
    return _current_attempt.get()


class ResponseFailureError(Exception):
    """Structured error returned in a failed Responses API response."""

    def __init__(self, error):
        self.code = error.get("code") if isinstance(error, dict) else getattr(error, "code", None)
        self.type = error.get("type") if isinstance(error, dict) else getattr(error, "type", None)
        self.body = {"error": {"code": self.code, "type": self.type}}
        super().__init__(str(getattr(error, "message", None) or (error.get("message") if isinstance(error, dict) else "") or "Response failed"))


def quota_failure_code(error):
    if not isinstance(error, (APIError, ResponseFailureError)):
        return None
    body = error.body if isinstance(error.body, dict) else {}
    nested = body.get("error") if isinstance(body.get("error"), dict) else {}
    codes = (getattr(error, "code", None), getattr(error, "type", None), body.get("code"),
             body.get("type"), nested.get("code"), nested.get("type"))
    if any(code in {"content_policy_violation", "safety_violation", "model_refusal", "refusal"} for code in codes if isinstance(code, str)):
        return None
    known = {"insufficient_quota", "organization_spend_limit_exceeded", "billing_hard_limit_reached", "billing_not_active"}
    for code in codes:
        if isinstance(code, str) and code in known:
            return code
    metadata = extract_provider_failure(error) or {}
    return metadata.get("provider_error_category") if metadata.get("quota_indicated") else None


def classify_frozen_transport_failure(
    error: BaseException, *, first_request: bool, proven_single_transport: bool, chat: bool = False,
    replay_safe: bool = True,
) -> RoutePreflightFailure | None:
    """Only SDK-proven rejection or a proven pre-send timeout is retry-safe."""
    if (chat and not replay_safe) or (not first_request and not chat):
        return None
    if chat and quota_failure_code(error):
        return RoutePreflightFailure("quota_exhausted")
    if isinstance(error, APIStatusError):
        body = error.body if isinstance(error.body, dict) else {}
        nested = body.get("error") if isinstance(body.get("error"), dict) else {}
        codes = (error.code, error.type, body.get("code"), body.get("type"),
                 nested.get("code"), nested.get("type"))
        if any(isinstance(code, str) and code in {
            "content_policy_violation",
            "safety_violation", "model_refusal", "refusal",
        } for code in codes):
            return None
        if not chat and any(isinstance(code, str) and code in {"authentication_error", "permission_error"} for code in codes):
            return None
        if error.status_code == 429:
            metadata = extract_provider_failure(error) or {}
            if metadata.get("quota_indicated") or "insufficient_quota" in codes:
                return RoutePreflightFailure("quota_exhausted") if chat else None
            return RoutePreflightFailure("rate_limited")
        if error.status_code == 503 or (chat and error.status_code in (500, 502, 504)):
            return RoutePreflightFailure("provider_unavailable")
        if chat and error.status_code in (401, 403):
            return RoutePreflightFailure("provider_unavailable")
        if error.status_code not in (401, 403) and error.code == "model_not_found":
            return RoutePreflightFailure("model_unavailable")
    if isinstance(error, APIConnectionError) and chat and replay_safe:
        return RoutePreflightFailure("provider_unavailable")
    if isinstance(error, APIConnectionError) and proven_single_transport:
        cause = error.__cause__
        if isinstance(cause, httpx.ConnectTimeout):
            return RoutePreflightFailure("connect_timeout")
    return None
