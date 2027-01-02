"""OpenAI への送信前の受付判定。追加の受付制御がない版では通常の有料 API 送信になる。"""
from __future__ import annotations

import hashlib
import inspect
from typing import Any

from .request_estimate import UnboundedRequestError, estimate_request_budget


def client_identity(client: Any) -> dict[str, str]:
    """Bind evidence to the actual SDK credential without exposing it."""
    key = getattr(client, "api_key", None)
    return {
        "api_key_sha256": hashlib.sha256(key.encode()).hexdigest() if isinstance(key, str) and key else "",
        "organization_id": str(getattr(client, "organization", "") or ""),
        "project_id": str(getattr(client, "project", "") or ""),
        "base_url": str(getattr(client, "base_url", "https://api.openai.com/v1/") or ""),
    }


def credential_identity(client: Any, config: Any = None) -> dict[str, str]:
    # edition:personal begin free-team
    from ..services import free_team_service
    return free_team_service.openai_credential_identity(client, config)
    # edition:personal end free-team
    return client_identity(client)


def billing_mode(config: Any, model: str | None = None) -> str:
    # edition:personal begin free-team
    from ..services import free_team_service
    return free_team_service.openai_billing_mode(config, model)
    # edition:personal end free-team
    return "paid"


def permission_blocked(exc: BaseException, config: Any) -> bool:
    # edition:personal begin free-team
    from ..services import free_team_service
    return free_team_service.openai_permission_blocked(exc, config)
    # edition:personal end free-team
    return False


async def execute_request(payload: Any, *, sender: Any, **options: Any) -> Any:
    """Send one reviewed request through the admission control of this edition."""
    # edition:personal begin free-team
    from ..services import free_team_service
    return await free_team_service.execute_budgeted_openai_request(payload, sender=sender, **options)
    # edition:personal end free-team
    value = sender(payload)
    return await value if inspect.isawaitable(value) else value


def request_budget_estimate(payload: Any) -> Any:
    # edition:personal begin free-team
    from ..services import free_team_service
    return free_team_service.request_budget_estimate(payload)
    # edition:personal end free-team
    return estimate_request_budget(payload)


def image_cost_exceeded() -> Exception:
    """The final verified wire request cannot fit its existing cost ceiling."""
    # edition:personal begin free-team
    from ..services.free_team_service import ComplimentaryImageCostExceeded
    return ComplimentaryImageCostExceeded()
    # edition:personal end free-team
    return UnboundedRequestError("image_cost_budget_exceeded")
