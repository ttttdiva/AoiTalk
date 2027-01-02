"""Authenticated PC registration, explicit selection and outbound-WS relay."""
from __future__ import annotations

from typing import Any, Literal
from src.runtime_paths import HOME_ROOT
from src.api.operations import Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.websockets import WebSocket, WebSocketDisconnect
from starlette.responses import Response, FileResponse
from pydantic import BaseModel, ConfigDict, Field

from ...services.pc_bridge_service import get_pc_bridge_hub, decode_screenshot
from ...services.pc_bridge_store import PcBridgeError


class BridgeRegistration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=80)
    machine_id: str | None = Field(default=None, min_length=1, max_length=128)


class BridgeSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    device_id: str | None = None
    session_id: str | None = None


class BridgeCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # Saved App Actions are dispatched only by AppActionRunService after the
    # release/input/idempotency checks.  The generic PC command endpoint must
    # never become a raw apps.start bypass.
    channel: Literal['browser', 'computer']
    action: str = Field(min_length=1, max_length=40)
    params: dict[str, Any] = Field(default_factory=dict)


class BridgeReply(BaseModel):
    success: bool = True
    result: dict[str, Any] = Field(default_factory=dict)


def register_pc_bridge_routes(app: Application, server) -> None:
    hub = get_pc_bridge_hub()

    def remote_enabled():
        return server.config.get("pc_bridge.remote_enabled", False) is True

    # Read by resolve_control_bridge: other PCs are only a target while this is on.
    hub.remote_control_enabled = remote_enabled

    def require_remote_enabled():
        if not remote_enabled():
            raise HTTPException(status_code=403, detail="pc_bridge_remote_disabled")

    def dedicated_enabled():
        from ...services.browser_agent_models import BrowserAgentSettings
        try:
            settings = BrowserAgentSettings.from_config(server.config)
            return settings.enabled and settings.dedicated_enabled
        except (ValueError, TypeError, AttributeError):
            return False
    hub.dedicated_enabled = dedicated_enabled

    async def owner(request):
        user = await server._get_user_info_from_request(request)
        if not user:
            raise HTTPException(401, 'Not authenticated')
        return str(user['id'])

    @app.get('/api/pc-bridge/devices', response_model=BridgeReply, operation_id='pc_bridge_list_devices')
    async def devices(request: Request):
        require_remote_enabled()
        return BridgeReply(result=await hub.devices(await owner(request)))

    @app.post('/api/pc-bridge/devices', response_model=BridgeReply, operation_id='pc_bridge_register_device')
    async def register(body: BridgeRegistration, request: Request):
        require_remote_enabled()
        try:
            result = await hub.store.register(await owner(request), body.name.strip(),
                                              body.machine_id.strip() if body.machine_id else None)
        except PcBridgeError as exc:
            raise HTTPException(400, str(exc)) from None
        return BridgeReply(result=result)

    @app.put('/api/pc-bridge/selection', response_model=BridgeReply, operation_id='pc_bridge_select_device')
    async def select(body: BridgeSelection, request: Request):
        require_remote_enabled()
        user_id = await owner(request)
        if body.session_id and not await server._websocket_session_allowed(body.session_id, user_id):
            raise HTTPException(403, 'Conversation access denied')
        try:
            await hub.store.select(user_id, body.device_id, body.session_id)
        except PcBridgeError as exc:
            raise HTTPException(404, str(exc)) from None
        return BridgeReply(result={'selected_device_id': body.device_id})

    @app.delete('/api/pc-bridge/devices/{device_id}', response_model=BridgeReply, operation_id='pc_bridge_revoke_device')
    async def revoke(device_id: str, request: Request):
        require_remote_enabled()
        try:
            await hub.revoke(await owner(request), device_id)
        except PcBridgeError as exc:
            raise HTTPException(404, str(exc)) from None
        return BridgeReply()

    @app.post('/api/pc-bridge/devices/{device_id}/command', response_model=BridgeReply, operation_id='pc_bridge_command')
    async def command(device_id: str, body: BridgeCommand, request: Request):
        require_remote_enabled()
        user_id = await owner(request)
        if body.channel == 'browser' and body.action.startswith('media_prepare_'):
            raise HTTPException(403, 'media preparation requires an approved MediaAction')
        try:
            await hub.store.resolve(user_id, device_id)
            result = await hub.call(user_id, device_id, body.channel, body.action, body.params)
        except PcBridgeError as exc:
            raise HTTPException(409, str(exc)) from None
        return BridgeReply(result=result)

    @app.get('/api/pc-bridge/devices/{device_id}/screen', operation_id='pc_bridge_screenshot',
             responses={200: {'content': {'image/jpeg': {}}}})
    async def screenshot(device_id: str, request: Request):
        require_remote_enabled()
        user_id = await owner(request)
        try:
            await hub.store.resolve(user_id, device_id)
            result = await hub.call(user_id, device_id, 'computer', 'screenshot')
            data = decode_screenshot(result)
        except PcBridgeError as exc:
            raise HTTPException(409, str(exc)) from None
        return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    @app.get('/api/pc-bridge/download', operation_id='pc_bridge_download')
    async def download(request: Request):
        require_remote_enabled()
        await owner(request)
        binary = HOME_ROOT / 'AoiTalk-PC-Bridge.exe'
        if not binary.is_file():
            raise HTTPException(404, 'Build-PC-Bridge.batを実行してexeを作成してください')
        return FileResponse(binary, filename=binary.name, media_type='application/octet-stream')

    @app.websocket('/api/pc-bridge/connect')
    async def connect(socket: WebSocket):
        import asyncio
        connection = None
        try:
            if server.config.get('pc_bridge.remote_enabled', False) is not True:
                await socket.close(code=4403, reason='pc_bridge_remote_disabled')
                return
            header = socket.headers.get('authorization', '')
            if not header.startswith('Bearer '):
                await socket.close(code=4401)
                return
            user_id, device = await hub.store.authenticate(header[7:])
            await socket.accept()
            hello = await asyncio.wait_for(socket.receive_json(), 10)
            if (not isinstance(hello, dict) or hello.get('type') != 'hello' or hello.get('protocol') != 1
                    or not isinstance(hello.get('capabilities'), list)
                    or any(item not in {'computer', 'browser', 'media_asset', 'media_prepare', 'dedicated_browser', 'apps'} for item in hello.get('capabilities', []))):
                await socket.close(code=4400)
                return
            if 'apps' in hello.get('capabilities', []):
                expected_machine = device.get('machine_id')
                if (not isinstance(expected_machine, str) or not expected_machine
                        or hello.get('machine_id') != expected_machine
                        or not isinstance(hello.get('boot_id'), str) or not hello.get('boot_id')):
                    await socket.close(code=4403)
                    return
            if server.config.get('pc_bridge.remote_enabled', False) is not True:
                await socket.close(code=4403, reason='pc_bridge_remote_disabled')
                return
            connection = hub.attach(user_id, device['id'], socket, hello)
            ready = {'type': 'ready', 'device_id': device['id'], 'name': device['name'],
                     'connection_epoch': connection.epoch}
            if 'apps' in connection.capabilities or 'dedicated_browser' in connection.capabilities:
                ready.update(owner_user_id=user_id, dedicated_browser_enabled=dedicated_enabled())
            if connection.media_preparation_backend == 'managed_profile':
                ready.update(owner_user_id=user_id, browser_profiles=await hub.store.browser_profiles(user_id))
            await socket.send_json(ready)
            while True:
                message = await asyncio.wait_for(socket.receive_json(), 45)
                if not isinstance(message, dict):
                    break
                hub.receive(connection, message)
        except PcBridgeError:
            await socket.close(code=4403)
        except (WebSocketDisconnect, asyncio.TimeoutError, ValueError, RuntimeError, TypeError):
            pass
        finally:
            if connection:
                hub.detach(connection)
