"""Fail-closed transport boundary for HiAPI requests."""
import json
import logging
import re

import httpx

from .route_billing import _get, paid_send_permitted

logger = logging.getLogger(__name__)
_FIELD = r"(?:reasoning_effort|(?<![a-z0-9_])thinking(?![a-z0-9_]))"
_REJECTION = re.compile(
    rf"{_FIELD}.{{0,40}}(?:not support|unsupported|not allowed|not permitted|unknown|unrecognized|unexpected|not accept|rejected|disallow|unprocessable|invalid parameter|invalid field|invalid value|invalid argument)"
    rf"|(?:not support|unsupported|not allowed|not permitted|unknown|unrecognized|unexpected|not accept|rejected|disallow|unprocessable|invalid parameter|invalid field|invalid value|invalid argument).{{0,40}}{_FIELD}"
    rf"|{_FIELD}(?: parameter| field)? is invalid",
    re.IGNORECASE,
)


def _message_rejects_thinking(message: str) -> bool:
    return _REJECTION.search(message) is not None


def _thinking_rejected(payload: bytes) -> bool:
    """思考指定そのものの不受理だけを真にする。invalid の一語では送り直さない。"""
    text = payload.decode("utf-8", "replace")
    try:
        body = json.loads(text)
    except (ValueError, TypeError):
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            param = str(error.get("param") or "").strip().lower()
            if param in {"thinking", "reasoning_effort"}:
                return True
            message = error.get("message")
            return _message_rejects_thinking(message if isinstance(message, str) else "")
        if isinstance(error, str):
            return _message_rejects_thinking(error)
        return False
    return _message_rejects_thinking(text)


def _request_without_thinking(config, request: httpx.Request, headers: httpx.Headers, extensions: dict) -> httpx.Request | None:
    try:
        body = json.loads(request.content)
    except (ValueError, TypeError, UnicodeError):
        return None
    if not isinstance(body, dict) or ("reasoning_effort" not in body and "thinking" not in body):
        return None
    body.pop("reasoning_effort", None)
    body.pop("thinking", None)
    rebuilt = httpx.Headers(headers)
    rebuilt.pop("content-length", None)
    name = _get(config, "hiapi.campaign.header_name", "")
    if isinstance(name, str) and name:
        rebuilt.pop(name, None)
    return httpx.Request(request.method, request.url, headers=rebuilt, json=body, extensions=extensions)


class HiAPITransport(httpx.AsyncBaseTransport):
    def __init__(self, config, transport=None):
        self.config = config
        self.transport = transport or httpx.AsyncHTTPTransport(retries=0)

    async def handle_async_request(self, request):
        if request.method != "POST" or request.url.path != "/v1/chat/completions":
            raise RuntimeError("HiAPI request path is not permitted")
        try:
            body = json.loads(await request.aread())
            model = body.get("model")
        except (ValueError, AttributeError, TypeError) as exc:
            raise RuntimeError("Invalid HiAPI request") from exc
        marker = _get(self.config, "route_billing.hiapi_campaign")
        if marker is not None:
            if (marker != "hiapi-bf2026" or model != "deepseek-v4.1-flash" or body.get("stream")
                    or request.headers.get("authorization") != f"Bearer {_get(self.config, 'hiapi_api_key', '')}"):
                raise RuntimeError("Invalid HiAPI campaign request")
        elif not paid_send_permitted(self.config, "hiapi", model):
            raise RuntimeError("HiAPI paid use is not permitted")
        from ..services.hiapi_campaign_authority import check_authority
        free = marker == "hiapi-bf2026"
        await check_authority(self.config, request, free=free)

        async def before_send(outgoing):
            await check_authority(self.config, outgoing, free=free)

        # Import at the boundary: absence of the accounting service must fail closed.
        from ..services.hiapi_campaign import guarded_request
        original_headers = httpx.Headers(request.headers)
        original_extensions = dict(request.extensions)
        response = await guarded_request(self.config, request, self.transport.handle_async_request, before_send=before_send)
        if response.status_code != 400:
            return response
        content = await response.aread()
        stripped = _request_without_thinking(self.config, request, original_headers, original_extensions)
        if stripped is None or not _thinking_rejected(content):
            return response
        logger.info("HiAPIがreasoning/thinkingを拒否したため、指定を外して1回だけ送り直します")
        await response.aclose()
        return await guarded_request(self.config, stripped, self.transport.handle_async_request, before_send=before_send)

    async def aclose(self):
        await self.transport.aclose()
