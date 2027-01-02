"""Private loopback API of the Decision gateway (``/api/decision-gateway/v1``)."""
from __future__ import annotations

import json
import logging
import os
import re

from src.api.operations import Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from ...decision_client.types import CONTRACT, DENIED
from ...services.decision_gateway import (
    SERVICE,
    DecisionGateway,
    app_for_token,
    load_registry,
    provision,
    registry_path,
)
from ...services.jev_decision_service import MAX_REQUEST_BYTES

PREFIX = "/api/decision-gateway/v1"
_log = logging.getLogger(__name__)
_FORWARDED = ("origin", "sec-fetch-site", "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto")


def is_native_loopback(request: Request) -> bool:
    """A same-machine native client: never a browser page and never a proxied request."""
    host = request.headers.get("host", "")
    return (
        request.client is not None
        and request.client.host == "127.0.0.1"
        and re.fullmatch(r"127\.0\.0\.1:\d{1,5}", host) is not None
        and not any(name in request.headers for name in _FORWARDED)
    )


async def bounded_json(request: Request) -> dict:
    """Read one size-limited JSON object and reject duplicate keys."""
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > MAX_REQUEST_BYTES + 512:
            raise HTTPException(413, "Request too large")

    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate")
            obj[key] = value
        return obj

    try:
        obj = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(400, "Invalid JSON") from None
    if not isinstance(obj, dict):
        raise HTTPException(400, "Invalid body")
    return obj


def _denied(status: int, reason: str) -> JSONResponse:
    return JSONResponse({"contract": CONTRACT, "status": DENIED, "reason_code": reason}, status_code=status)


def base_url() -> str:
    port = os.environ.get("AOITALK_WEB_PORT", "").strip()
    return f"http://127.0.0.1:{port if port.isdecimal() else '3000'}"


def register_decision_gateway_routes(app: Application, gateway: DecisionGateway) -> None:
    @app.get(PREFIX + "/health", include_in_schema=False)
    async def health(request: Request):
        if not is_native_loopback(request):
            return _denied(403, "gateway_forbidden")
        return {"service": SERVICE, "contract": CONTRACT, "status": "ok"}

    @app.post(PREFIX + "/decide", include_in_schema=False)
    async def decide(request: Request):
        if not is_native_loopback(request):
            return _denied(403, "gateway_forbidden")
        app_id = app_for_token(request.headers.get("authorization", ""), gateway.registry)
        if not app_id:
            return _denied(401, "gateway_auth_failed")
        return await gateway.decide(app_id, await bounded_json(request))


def install_decision_gateway(app: Application, config) -> DecisionGateway:
    gateway = DecisionGateway(config, load_registry(registry_path()))
    register_decision_gateway_routes(app, gateway)
    return gateway


def publish_decision_gateway(gateway: DecisionGateway) -> None:
    """Publish the endpoint and the per-application keys (server startup only)."""
    try:
        provision(gateway.registry, base_url=base_url())
    except OSError as exc:
        # Applications then see "not registered" and keep working standalone.
        _log.warning("Decision gateway provisioning failed: %s", type(exc).__name__)
