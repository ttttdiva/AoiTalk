"""Mistral included API transport (separate from official Vibe CLI auth)."""
from __future__ import annotations

import json
import os

import httpx

from ..services.mistral_quota import BASE_URL

PROVIDER = "mistral"
MODELS = {
    "deepseek-v4-1-flash-1017": ("DeepSeek V4.1 Flash 1017", 0.30, 1.20),
    "zai-glm-5-3-flash": ("GLM 5.3 Flash", 0.15, 0.50),
}
MODEL_IDS = frozenset(MODELS)


def configured_key(config=None) -> str:
    getter = getattr(config, "get", None)
    values = (getter("mistral_api_key", "") if callable(getter) else "",
              os.getenv("MISTRAL_FREE_API_KEY", ""), os.getenv("MISTRAL_API_KEY", ""))
    return next((str(v).strip() for v in values if v and str(v).strip()), "")


def available(config=None) -> bool:
    from .route_billing import _get
    missing = object()
    value = _get(config, "mistral.included_api_enabled", missing)
    confirmed = (os.getenv("MISTRAL_INCLUDED_API_ENABLED", "").strip().casefold() in {"1", "true"}
                 if value is missing else value is True)
    return bool(confirmed and configured_key(config))


class MistralIncludedTransport(httpx.AsyncBaseTransport):
    """Subscription-only API transport.

    Enable only after the account owner confirms the included API plan and
    PAYG OFF. The provider rejects exhaustion; no balance preflight.
    """
    def __init__(self, config, *, api_key: str, transport=None):
        self.config = config
        self.api_key = api_key
        self.transport = transport or httpx.AsyncHTTPTransport(
            retries=0, limits=httpx.Limits(max_keepalive_connections=0))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        def error(status, message):
            return httpx.Response(status, request=request, json={"error": {"message": message}})
        if (request.method != "POST" or str(request.url) != BASE_URL + "/chat/completions"
                or request.headers.get("authorization") != "Bearer " + self.api_key
                or not available(self.config) or self.api_key != configured_key(self.config)):
            return error(403, "Mistral included API not enabled")
        try:
            body = json.loads(await request.aread())
        except (TypeError, ValueError):
            return error(400, "Invalid Mistral request")
        if not isinstance(body, dict) or body.get("model") not in MODEL_IDS:
            return error(400, "Unknown Mistral model")
        return await self.transport.handle_async_request(request)

    async def aclose(self):
        await self.transport.aclose()
