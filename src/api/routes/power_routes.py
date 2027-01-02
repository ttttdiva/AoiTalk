"""自宅 LAN の電源制御（src/power_control）と AoiTalk 本体の接点。

- ``GET /api/power/lan-control``: 管理者のモバイルへ、電源エージェントの接続先と
  ペアリング鍵を渡す（モバイルはサーバー停止中の操作に使う）。
- ``POST /api/power/local-stop``: 同じ PC の電源エージェントだけが呼ぶ正常終了。
  プロキシを経由しない loopback と鍵の署名を要求し、停止の判定は
  ``/api/admin/shutdown`` と同じゲートを使う（処理中は 409）。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from src.api.operations import Depends, Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import ValidationError

from ...features import Features
from ...power_control import protocol
from ...power_control.controller import LOCAL_STOP_PATH, port_is_open
from ...power_control.settings import PowerSettings, PowerSettingsError, load_settings

if TYPE_CHECKING:
    from ..server import WebChatServer
    from .system_routes import _ShutdownPayload

logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 1024
_FORWARDING_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip")
_NO_STORE = {"Cache-Control": "no-store"}

GracefulStop = Callable[["_ShutdownPayload"], Awaitable[JSONResponse]]


def _is_direct_loopback(request: Request) -> bool:
    peer = request.client.host if request.client else ""
    if peer not in ("127.0.0.1", "::1"):
        return False
    return not any(name in request.headers for name in _FORWARDING_HEADERS)


def _settings() -> PowerSettings | None:
    """有効な電源制御の設定。Enterprise と未設定では None。"""
    if Features.is_enterprise():
        return None
    settings = load_settings()
    return settings if settings.enabled else None


def register_power_routes(
    app: Application,
    server: "WebChatServer",
    require_auth,
    payload_model: type["_ShutdownPayload"],
    graceful_stop: GracefulStop,
) -> None:
    nonces = protocol.NonceCache()

    @app.get("/api/power/lan-control", include_in_schema=False)
    async def get_lan_control(request: Request, _: None = Depends(require_auth)):
        """管理者限定: 宅内 LAN の電源エージェントの接続先と鍵。"""
        if not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Admin only")
        try:
            settings = _settings()
            if settings is None:
                return JSONResponse({"enabled": False}, headers=_NO_STORE)
            host = await asyncio.to_thread(settings.resolved_lan_host)
            if not host:
                return JSONResponse(
                    {"enabled": False, "error": "lan_address_unknown"}, headers=_NO_STORE
                )
            key = await asyncio.to_thread(protocol.ensure_pairing_key, settings.key_path)
            running = await asyncio.to_thread(port_is_open, host, settings.lan_port)
        except (PowerSettingsError, OSError):
            logger.warning("電源制御の設定を読み込めません", exc_info=True)
            return JSONResponse(
                {"enabled": False, "error": "config_invalid"}, headers=_NO_STORE
            )
        return JSONResponse(
            {
                "enabled": True,
                "protocol": protocol.PROTOCOL_VERSION,
                "lan_url": settings.lan_url(),
                "key": key,
                "agent_running": running,
            },
            headers=_NO_STORE,
        )

    @app.post(LOCAL_STOP_PATH, include_in_schema=False)
    async def local_stop(request: Request):
        """同じ PC の電源エージェント専用の正常終了。"""
        if not _is_direct_loopback(request):
            raise HTTPException(status_code=404, detail="Not Found")
        try:
            settings = _settings()
        except PowerSettingsError:
            settings = None
        key = protocol.read_pairing_key(settings.key_path) if settings else None
        if not key:
            raise HTTPException(status_code=404, detail="Not Found")
        body = await request.body()
        if len(body) > _MAX_BODY_BYTES:
            return JSONResponse({"success": False, "error": "invalid_request"}, status_code=422)
        try:
            protocol.verify_request(key, "POST", LOCAL_STOP_PATH, request.headers, body, nonces)
        except protocol.SignatureError as exc:
            return JSONResponse({"success": False, "error": exc.code}, status_code=401)
        try:
            payload = payload_model.model_validate_json(body)
        except (ValueError, ValidationError):
            return JSONResponse({"success": False, "error": "invalid_request"}, status_code=422)
        logger.info("電源エージェントから正常終了の依頼を受けました")
        return await graceful_stop(payload)
