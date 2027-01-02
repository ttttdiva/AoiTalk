"""Drama3 character voice settings, reference assets, preview and lifecycle API."""

from __future__ import annotations

import asyncio
import io
import inspect
import logging
import uuid
import wave
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

from src.api.operations import Operations, Body, Depends, File, Form
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from ...features import Features
from ...services.character_drama3_voice_service import (
    DRAMA3_SAMPLE_RATE,
    Drama3Error,
    Drama3VoiceService,
    get_drama3_voice_service,
)
from ...services.character_service import CharacterNotFoundError, get_character
from ...services.character_voice_asset_service import (
    DRAMA3_ASSET_KEY,
    MAX_DRAMA3_REFERENCE_ASSETS,
    MAX_ASSET_BYTES,
    CharacterVoiceAssetError,
    CharacterVoiceAssetNotFoundError,
    CharacterVoiceAssetService,
    get_character_voice_asset_service,
)
from .character_voice_routes import _asset_download_filename, _read_upload_bounded

logger = logging.getLogger(__name__)


def _drama3_sample_rate(audio: bytes) -> int:
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            return int(wav.getframerate())
    except (OSError, wave.Error, EOFError, ValueError):
        return DRAMA3_SAMPLE_RATE


class Drama3ReferenceAssetOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_ids: list[str] = Field(min_length=1, max_length=MAX_DRAMA3_REFERENCE_ASSETS)


class Drama3PreviewRequest(BaseModel):
    """Drama3 preview with request-local overrides for unsaved UI settings."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=20_000)
    model: str | None = Field(default=None, max_length=64)
    voice: str | None = Field(default=None, max_length=1_000)
    emotion: str | None = Field(default=None, max_length=1_000)
    seed: int | None = Field(default=None, ge=0, le=2**53 - 1)
    temperature: float | None = Field(default=None, gt=0.0)
    top_k: int | None = Field(default=None, ge=1, le=4097)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    # Assets are persisted first so the server can enforce character scope and
    # resolve paths inside its owned storage root.
    # None means all saved refs; [] explicitly means no references.
    reference_asset_ids: list[str] | None = Field(default=None, max_length=MAX_DRAMA3_REFERENCE_ASSETS)
    response_format: Literal["wav", "pcm"] = "wav"
    request_id: str | None = Field(default=None, min_length=1, max_length=128)


class Drama3UnloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The body is intentionally empty today. Keeping a schema rejects an
    # arbitrary model/path from becoming an implicit unload selector.
    pass


def _enabled() -> None:
    if not Features.tts_output():
        raise HTTPException(status_code=403, detail="このサーバーでは読み上げが無効です。")


def _http_error(exc: Exception) -> HTTPException:
    status = int(getattr(exc, "status_code", 500))
    detail = getattr(exc, "message", None) or str(exc)
    return HTTPException(status_code=status, detail=detail)


async def _service_asset_call(service: Any, method_name: str, fallback_name: str, *args: Any, **kwargs: Any) -> Any:
    method = getattr(service, method_name, None)
    if not callable(method):
        method = getattr(service, fallback_name, None)
        if not callable(method):
            raise CharacterVoiceAssetError("Drama3 参照音声サービスが利用できません", 503)
        kwargs.setdefault("asset_key", DRAMA3_ASSET_KEY)
    result = method(*args, **kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


async def _drama3_assets(service: Any, character_id: str) -> dict[str, Any]:
    return await _service_asset_call(service, "list_drama3_assets", "list_assets", character_id)


async def _drama3_asset(service: Any, character_id: str, asset_id: str) -> dict[str, Any]:
    return await _service_asset_call(service, "get_drama3_asset", "get_asset", character_id, asset_id)


async def _drama3_asset_path(service: Any, character_id: str, asset_id: str) -> Path:
    return await _service_asset_call(
        service,
        "resolve_drama3_asset_path",
        "resolve_asset_path",
        character_id,
        asset_id,
    )


def _preview_overrides(payload: Drama3PreviewRequest) -> dict[str, Any]:
    values = {
        key: value
        for key, value in {
            "model": payload.model,
            "voice": payload.voice,
            "emotion": payload.emotion,
            "seed": payload.seed,
            "temperature": payload.temperature,
            "top_k": payload.top_k,
            "top_p": payload.top_p,
        }.items()
        if value is not None
    }
    return values


async def _reference_payload(
    character_id: str,
    service: CharacterVoiceAssetService,
    asset_ids: list[str] | None,
) -> list[dict[str, str]]:
    listing = await _drama3_assets(service, character_id)
    assets = listing.get("assets", []) if isinstance(listing, Mapping) else []
    by_id = {
        str(item.get("id")): item
        for item in assets
        if isinstance(item, Mapping) and item.get("id")
    }
    selected = list(by_id) if asset_ids is None else asset_ids
    references: list[dict[str, str]] = []
    for asset_id in selected:
        key = str(asset_id)
        asset = by_id.get(key)
        if asset is None:
            raise CharacterVoiceAssetNotFoundError(key)
        transcript = asset.get("transcript")
        if not isinstance(transcript, str) or not transcript.strip():
            # Fail closed for old/incomplete metadata instead of sending an
            # unlabelled waveform to a conditioning model.
            raise CharacterVoiceAssetError(
                f"Drama3 参照音声の文字起こしがありません: {key}",
                status_code=422,
            )
        path = await _drama3_asset_path(service, character_id, key)
        references.append({"path": str(path), "transcript": transcript})
    return references


async def _await_synthesis_with_disconnect(
    request: Request,
    synthesis: asyncio.Task[Any],
    *,
    operation_id: str,
    voice_service: Drama3VoiceService,
) -> Any:
    """Observe ASGI disconnects and cancel only this request's task."""

    async def watch_disconnect() -> bool:
        while True:
            try:
                if await request.is_disconnected():
                    return True
            except asyncio.CancelledError:
                raise
            except Exception:
                # A broken receive channel is not evidence of a disconnect;
                # let the synthesis result determine the response.
                return False
            await asyncio.sleep(0.05)

    watcher = asyncio.create_task(watch_disconnect())
    try:
        done, _pending = await asyncio.wait(
            {synthesis, watcher},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if watcher in done and watcher.result():
            await voice_service.cancel(operation_id)
            if not synthesis.done():
                synthesis.cancel()
            try:
                await synthesis
            except asyncio.CancelledError:
                pass
            raise HTTPException(status_code=499, detail="Drama3試聴が切断されました")
        return await synthesis
    finally:
        if not watcher.done():
            watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass


async def _preview(
    request: Request,
    payload: Drama3PreviewRequest,
    *,
    character_id: str | None,
    app_instance: Any,
    asset_service: CharacterVoiceAssetService,
    voice_service: Drama3VoiceService,
) -> Response:
    _enabled()
    if character_id is None:
        parameters: dict[str, Any] = {}
        references: list[dict[str, str]] = []
    else:
        character = await get_character(character_id)
        parameters = character.get("voice_parameters") or {}
        if not isinstance(parameters, dict):
            parameters = {}
        references = await _reference_payload(
            character_id,
            asset_service,
            payload.reference_asset_ids,
        )
        selected_voice = (payload.voice if payload.voice is not None else parameters.get("drama3_voice", "none"))
        if payload.reference_asset_ids and str(selected_voice or "none").strip().casefold() != "none":
            raise HTTPException(
                status_code=422,
                detail="Drama3 の voice.gguf と明示的な参照音声は同時に指定できません",
            )

    operation_id = str(payload.request_id or uuid.uuid4())
    synthesis = asyncio.create_task(
        voice_service.synthesize(
            payload.text,
            parameters,
            reference_wavs=references,
            overrides=_preview_overrides(payload),
            response_format=payload.response_format,
            request_id=operation_id,
        )
    )
    try:
        _operation_id, audio = await _await_synthesis_with_disconnect(
            request,
            synthesis,
            operation_id=operation_id,
            voice_service=voice_service,
        )
    except asyncio.CancelledError:
        await voice_service.cancel(operation_id)
        raise
    except Drama3Error as exc:
        raise _http_error(exc) from exc
    except (CharacterVoiceAssetError, CharacterNotFoundError) as exc:
        raise _http_error(exc) from exc
    except Exception as exc:
        logger.exception("Drama3 試聴生成エラー")
        raise HTTPException(status_code=502, detail="Drama3 試聴の生成に失敗しました") from exc
    finally:
        # If Starlette/client aborts a request, ensure the task is cancelled.
        if synthesis.cancelled():
            await voice_service.cancel(operation_id)
    return Response(
        content=audio,
        media_type="audio/wav",
        headers={
            "X-Sample-Rate": str(_drama3_sample_rate(bytes(audio))),
            "X-Request-ID": operation_id,
            "Cache-Control": "no-store",
        },
    )


def build_drama3_voice_router(
    app_instance: Any = None,
    require_auth: Callable[..., Any] | None = None,
    *,
    service: CharacterVoiceAssetService | None = None,
    voice_service: Drama3VoiceService | None = None,
) -> Operations:
    """Build authenticated Drama3 routes without changing existing TTS routes."""

    if require_auth is None:
        async def require_auth(_request: Request) -> None:  # type: ignore[no-redef]
            return None

    asset_service = service or get_character_voice_asset_service()
    runtime_service = voice_service or get_drama3_voice_service(app_instance)
    router = Operations(tags=["drama3-voice"])
    request_scopes: dict[str, tuple[str, str | None]] = {}

    async def principal_for_request(request: Request) -> str:
        getter = getattr(app_instance, "_get_user_info_from_request", None)
        if not callable(getter):
            return "default_user"
        try:
            value = getter(request)
            if inspect.isawaitable(value):
                value = await value
            if isinstance(value, Mapping) and value.get("id"):
                return str(value["id"])
            raise HTTPException(status_code=401, detail="Unauthorized")
        except HTTPException:
            raise
        except Exception:
            logger.debug("Drama3 principal取得に失敗", exc_info=True)
            raise HTTPException(status_code=503, detail="認証主体を確認できません")

    @router.get("/api/tts/drama3/health")
    async def drama3_health(_: Any = Depends(require_auth)) -> Any:
        _enabled()
        try:
            return await runtime_service.health()
        except Drama3Error as exc:
            raise _http_error(exc) from exc

    @router.get("/api/tts/drama3/models")
    async def drama3_models(_: Any = Depends(require_auth)) -> Any:
        _enabled()
        try:
            return await runtime_service.models()
        except Drama3Error as exc:
            raise _http_error(exc) from exc

    @router.post("/api/tts/drama3/unload")
    async def drama3_unload(
        _body: Drama3UnloadRequest = Body(default_factory=Drama3UnloadRequest),
        _: Any = Depends(require_auth),
    ) -> Any:
        _enabled()
        try:
            return await runtime_service.unload()
        except Drama3Error as exc:
            raise _http_error(exc) from exc

    @router.post("/api/tts/drama3/preview", response_class=Response)
    async def drama3_global_preview(
        request: Request,
        payload: Drama3PreviewRequest,
        _: Any = Depends(require_auth),
    ) -> Response:
        operation_id = payload.request_id
        principal = await principal_for_request(request)
        registered = False
        if operation_id:
            scope = (principal, None)
            if request_scopes.get(operation_id) is not None:
                raise HTTPException(status_code=409, detail="Drama3 request_id は既に使用中です")
            request_scopes[operation_id] = scope
            registered = True
        try:
            return await _preview(
                request,
                payload,
                character_id=None,
                app_instance=app_instance,
                asset_service=asset_service,
                voice_service=runtime_service,
            )
        finally:
            if registered and request_scopes.get(operation_id) == (principal, None):
                request_scopes.pop(operation_id, None)

    @router.post("/api/tts/drama3/cancel/{request_id}")
    async def drama3_global_cancel(
        request_id: str,
        request: Request,
        _: Any = Depends(require_auth),
    ) -> Any:
        _enabled()
        principal = await principal_for_request(request)
        if request_scopes.get(request_id) != (principal, None):
            raise HTTPException(status_code=404, detail="Drama3試聴が見つかりません")
        return {"success": True, "request_id": request_id, "cancelled": await runtime_service.cancel(request_id)}

    @router.get("/api/characters/manage/{character_id}/voice-assets/drama3")
    async def list_drama3_assets(character_id: str, _: Any = Depends(require_auth)) -> Any:
        _enabled()
        try:
            return JSONResponse(content={"success": True, **(await _drama3_assets(asset_service, character_id))})
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc

    @router.post("/api/characters/manage/{character_id}/voice-assets/drama3")
    async def upload_drama3_asset(
        character_id: str,
        file: UploadFile = File(...),
        transcript: str = Form(...),
        display_name: str | None = Form(None),
        _: Any = Depends(require_auth),
    ) -> Any:
        _enabled()
        if not transcript.strip():
            raise HTTPException(status_code=422, detail="Drama3 の参照音声には文字起こしが必要です")
        try:
            content = await _read_upload_bounded(file, max_bytes=MAX_ASSET_BYTES)
            method = getattr(asset_service, "add_drama3_asset", None)
            if callable(method):
                asset = await method(
                    character_id,
                    content,
                    filename=file.filename or "reference.wav",
                    display_name=display_name,
                    source_kind="upload",
                    transcript=transcript,
                )
            else:
                asset = await asset_service.add_asset(
                    character_id,
                    content,
                    filename=file.filename or "reference.wav",
                    display_name=display_name,
                    source_kind="upload",
                    asset_key=DRAMA3_ASSET_KEY,
                    transcript=transcript,
                )
            return JSONResponse(content={"success": True, "asset": asset}, status_code=201)
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc

    @router.get("/api/characters/manage/{character_id}/voice-assets/drama3/{asset_id}/content")
    async def get_drama3_asset_content(character_id: str, asset_id: str, _: Any = Depends(require_auth)) -> Any:
        _enabled()
        try:
            metadata = await _drama3_asset(asset_service, character_id, asset_id)
            path = await _drama3_asset_path(asset_service, character_id, asset_id)
            return FileResponse(
                path,
                media_type="audio/wav",
                filename=_asset_download_filename(metadata),
                content_disposition_type="inline",
                headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
            )
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc

    @router.get("/api/characters/manage/{character_id}/voice-assets/drama3/{asset_id}")
    async def get_drama3_asset(character_id: str, asset_id: str, _: Any = Depends(require_auth)) -> Any:
        _enabled()
        try:
            return {"success": True, "asset": await _drama3_asset(asset_service, character_id, asset_id)}
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc

    @router.delete("/api/characters/manage/{character_id}/voice-assets/drama3/{asset_id}")
    async def delete_drama3_asset(character_id: str, asset_id: str, _: Any = Depends(require_auth)) -> Any:
        _enabled()
        try:
            method = getattr(asset_service, "delete_drama3_asset", None)
            if callable(method):
                removed = await method(character_id, asset_id)
            else:
                removed = await asset_service.delete_asset(character_id, asset_id, asset_key=DRAMA3_ASSET_KEY)
            return {"success": True, "asset": removed}
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc

    @router.patch("/api/characters/manage/{character_id}/voice-assets/drama3/order")
    async def reorder_drama3_assets(
        character_id: str,
        body: Drama3ReferenceAssetOrderRequest,
        _: Any = Depends(require_auth),
    ) -> Any:
        _enabled()
        try:
            method = getattr(asset_service, "reorder_drama3_assets", None)
            if callable(method):
                assets = await method(character_id, body.asset_ids)
            else:
                assets = await asset_service.reorder_assets(
                    character_id,
                    body.asset_ids,
                    asset_key=DRAMA3_ASSET_KEY,
                )
            return {"success": True, "assets": assets}
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc

    @router.post("/api/characters/manage/{character_id}/voice-assets/drama3/preview", response_class=Response)
    async def preview_drama3_voice(
        request: Request,
        character_id: str,
        payload: Drama3PreviewRequest,
        _: Any = Depends(require_auth),
    ) -> Response:
        operation_id = payload.request_id
        principal = await principal_for_request(request)
        scope = (principal, character_id)
        registered = False
        if operation_id:
            if request_scopes.get(operation_id) is not None:
                raise HTTPException(status_code=409, detail="Drama3 request_id は既に使用中です")
            request_scopes[operation_id] = scope
            registered = True
        try:
            return await _preview(
                request,
                payload,
                character_id=character_id,
                app_instance=app_instance,
                asset_service=asset_service,
                voice_service=runtime_service,
            )
        finally:
            if registered and request_scopes.get(operation_id) == scope:
                request_scopes.pop(operation_id, None)

    @router.post("/api/characters/manage/{character_id}/voice-assets/drama3/cancel/{request_id}")
    async def cancel_drama3_preview(
        character_id: str,
        request_id: str,
        request: Request,
        _: Any = Depends(require_auth),
    ) -> Any:
        _enabled()
        # Touch character scope before cancelling so one authenticated client
        # cannot use this route as a generic runtime task-kill endpoint.
        try:
            await get_character(character_id)
        except CharacterNotFoundError as exc:
            raise _http_error(exc) from exc
        principal = await principal_for_request(request)
        if request_scopes.get(request_id) != (principal, character_id):
            raise HTTPException(status_code=404, detail="Drama3試聴が見つかりません")
        return {"success": True, "request_id": request_id, "cancelled": await runtime_service.cancel(request_id)}

    # Fixed suffixes must be checked before ``{asset_id}`` by Starlette.
    router.routes.sort(key=lambda route: route.path.count("{"))
    return router


__all__ = [
    "Drama3PreviewRequest",
    "Drama3ReferenceAssetOrderRequest",
    "build_drama3_voice_router",
]
