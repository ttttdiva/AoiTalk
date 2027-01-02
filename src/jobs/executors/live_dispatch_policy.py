"""Local admission at a real model-send boundary, not when reading a receipt."""

from src.jobs import fallback, model_ledger, model_selection, routing


class ModelSendBlocked(Exception):
    """This turn was not sent; the previous turns and their usage still count."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def require_model_send(config, attempt) -> None:
    """Use the current config and this step's canonical adapter role.

    This function has no provider/transport I/O. Reconciliation must not call
    it unless it is about to start a genuinely new inference.
    """
    route = attempt.route
    meta = attempt.metadata or {}
    role = meta.get("aoidots_model_policy_role")
    if attempt.agent_id == attempt.agent_revision_id == "desk":
        role = "desk"  # the internal desk adapter, never the Job's role default
    if off := model_ledger.route_disabled_by(config, route.executor, route.provider, route.model):
        raise ModelSendBlocked("harness_paused" if off == "provider" else "model_disabled")
    from src.jobs.purpose_selection import match
    policy = model_selection.settings(config)
    if role or match(policy, route.executor, route.provider, route.model):
        reason = model_selection.dispatch_block_reason(
            route.model, role or "worker", policy,
            executor=route.executor, provider=route.provider,
            difficulty=meta.get("aoidots_model_policy_difficulty"), config=config,
            release=model_selection.NOMINATED if meta.get("owner_named") is True else None,
        )
        if reason:
            raise ModelSendBlocked(reason)
    free_only = meta.get("free_only_api") is True or route.options.get("free_only_api") is True
    if not routing.route_within_policy(
        route, config, free_only_api=free_only, local_only=meta.get("local_only") is True,
    ):
        raise ModelSendBlocked("execution_policy")
    if fallback.is_paid_entry(route) or route.options.get("prepaid_auto") is True:
        if role == "desk" or free_only:
            raise ModelSendBlocked("paid_policy")
        from src.jobs.prepaid_allowance import enabled_for

        if (route.executor != "api_llm" or route.options.get("paid_permitted") is not True
                or not enabled_for(config, route.provider, model=route.model)):
            raise ModelSendBlocked("paid_policy")
