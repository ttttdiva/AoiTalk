"""KT の中継で使う API クライアントと、経路選出に必要な能力・課金区分。"""
from __future__ import annotations

from typing import Any

from src.jobs.routing import api_billing_route
from src.jobs.types import AttemptInput, ExecutorCapabilities, FailureClass, RouteEntry
from src.llm.route_billing import explicit_output_limit
from src.services.runtime_policy_utils import config_get


def _output_token_limit(attempt: AttemptInput, config: Any) -> int | None:
    # Provider output limits are independent of the total Attempt budget and
    # context window. In particular, Vercel's free-price guard refuses a send
    # exceeding its catalog cap even when the selected model is otherwise valid.
    from src.llm.provider_extensions import provider_spec
    spec = provider_spec(attempt.route.provider)
    model = spec.model(attempt.route.model) if spec is not None else None
    return explicit_output_limit(
        attempt.budget.max_tokens, attempt.route.options.get("max_output_tokens"),
        config_get(config, "runtime.target_max_output_tokens"),
        model.output if model is not None else None,
    )


def route_supports_images(route: RouteEntry) -> bool:
    from src.services.llm_model_catalog import model_supports_vision
    return (route.executor == "api_llm"
            and route.provider in {"openai", "openrouter", "deepinfra", "openai_compatible_local"}
            and model_supports_vision(route.provider, route.model or "") is True)


def client_failure_class(output: str) -> FailureClass | None:
    """Classify user-facing failure texts that LLM clients return as content.

    The local OpenAI-compatible client answers an empty body, a loading model
    or a failed call with an explanatory message instead of raising.  A Job
    Attempt must not settle that message as the Step's successful output.
    """
    from src.llm.openai_compatible_local_engine import (LOCAL_MODEL_CONTEXT_OVERFLOW_RESPONSE, LOCAL_MODEL_EMPTY_RESPONSE,
                                                        LOCAL_MODEL_LOADING_RESPONSE, LOCAL_MODEL_SERVER_START_FAILED_RESPONSE,
                                                        STRATA_MODEL_SERVER_START_FAILED_RESPONSE)
    text = (output or "").strip()
    if not text or text.startswith(LOCAL_MODEL_EMPTY_RESPONSE) or text.startswith(LOCAL_MODEL_CONTEXT_OVERFLOW_RESPONSE):
        return FailureClass.INVALID_OUTPUT
    if (text.startswith((LOCAL_MODEL_LOADING_RESPONSE, LOCAL_MODEL_SERVER_START_FAILED_RESPONSE, STRATA_MODEL_SERVER_START_FAILED_RESPONSE))
            or text in {"ローカルLLMサーバーへ接続できません。サーバーが起動しているか、base_url 設定を確認してください。",
                        "すみません。ローカルLLMの呼び出しでエラーが発生しました。"}):
        return FailureClass.UNAVAILABLE
    return None


class ApiLLMExecutor:
    id = "api_llm"

    def __init__(self, context: Any):
        self.context = context

    def capabilities(self, route: RouteEntry) -> ExecutorCapabilities:
        """Workspace writes depend on the attempt tool_ids and existing tool policy."""
        from src.services.model_roles_service import route_billing_class
        billing = route_billing_class(self.context.config, api_billing_route(route))
        scope = str(route.provider or self.id)
        # edition:personal begin free-team
        # A free-team candidate defines the shared quota unit. Do not split
        # paid/account-wide routes, or guess when candidates disagree.
        from src.services.free_team_service import complimentary_candidate_matches_model, free_team_profile
        if billing == "free" and route.provider == "openai":
            from src.memory.models.free_team import OPENAI_DAILY_QUOTA_GROUPS
            from src.services.free_team_service import complimentary_model_group

            group = complimentary_model_group(route.model or "")
            quota_id = next((key for key, value in OPENAI_DAILY_QUOTA_GROUPS.items() if value == group), None)
            if quota_id:
                scope = f"free-team:{quota_id}"
        elif billing == "free" and route.provider == "openrouter":
            # The router and explicit :free IDs consume the same account
            # limits, including IDs absent from the routing profile.
            scope = "free-team:openrouter-free-rpd,openrouter-free-rpm"
        elif billing == "free":
            candidates = free_team_profile()["candidates"]
            matches = {tuple(sorted(str(q) for q in candidate.get("quota_pool_ids", []) if q))
                       for candidate_id, candidate in candidates.items() if isinstance(candidate, dict)
                       and candidate.get("provider") == route.provider
                       and complimentary_candidate_matches_model(candidate_id, candidate.get("model"), route.model)}
            if len(matches) == 1:
                ids = matches.pop()
                if ids:
                    scope = "free-team:" + ",".join(ids)
        # edition:personal end free-team
        return ExecutorCapabilities("native", False, False, True, True,
                                    scope, billing, True, scoped_parallel_read=True,
                                    scoped_workspace_write=True)

    def _create_client(self, attempt: AttemptInput) -> Any:
        from src.llm.manager import create_llm_client_for_target
        from src.llm.route_billing import apply_route_billing
        config = self.context.config
        if attempt.route.provider == "anthropic":
            from src.jobs.prepaid_allowance import credit_active
            if not credit_active(config, "anthropic", model=attempt.route.model):
                from src.services.agent_route_fallback_policy import RoutePreflightFailure
                raise RoutePreflightFailure("provider_unavailable")
        if attempt.route.provider in {"kimi", "deepseek", "deepinfra"}:
            from src.llm.route_billing import provider_paid_permitted
            if not provider_paid_permitted(config, attempt.route.provider):
                from src.services.agent_route_fallback_policy import RoutePreflightFailure
                raise RoutePreflightFailure("provider_unavailable")
        # A saved route may predate a restricted retry or a change to the
        # account. Recheck eligibility before constructing any direct client.
        if (attempt.metadata.get("free_only_api") is True
                or attempt.route.provider in {"gemini", "google", "google-genai", "google-gemini"}
                or attempt.route.options.get("gemini_credit_auto") is True
                or attempt.route.options.get("prepaid_auto") is True):
            from src.jobs.routing import route_within_policy
            from src.services.agent_route_fallback_policy import RoutePreflightFailure
            if not route_within_policy(attempt.route, config,
                    free_only_api=attempt.metadata.get("free_only_api") is True,
                    local_only=attempt.metadata.get("local_only") is True):
                raise RoutePreflightFailure("provider_unavailable")
        options = dict(attempt.route.options)
        options.update({"lightweight_client": True, "ephemeral_session_client": True})
        limit = _output_token_limit(attempt, self.context.config)
        if limit is not None:
            options["max_output_tokens"] = limit
        return create_llm_client_for_target(apply_route_billing(config, api_billing_route(attempt.route)), provider=attempt.route.provider or "",
            model=attempt.route.model or "", effort=attempt.route.effort or "",
            provider_options=options, allow_construction_fallback=False)
