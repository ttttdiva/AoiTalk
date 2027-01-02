"""キャラクター Irodori 参照音声資産・WASAPI 録音・試聴 API。"""

from __future__ import annotations

import asyncio
import io
import inspect
import logging
import uuid
import wave
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable, Optional

from src.api.operations import Operations, Body, Depends, File, Form, Query
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from ...features import Features
from ...services.character_service import CharacterNotFoundError, get_character
from ...services.character_voice_asset_service import (
    DRAMA3_ASSET_KEY,
    IRODORI_ASSET_KEY,
    MAX_DRAMA3_REFERENCE_ASSETS,
    MAX_ASSET_BYTES,
    CharacterVoiceAssetCharacterNotFoundError,
    CharacterVoiceAssetError,
    CharacterVoiceAssetNotFoundError,
    CharacterVoiceAssetService,
    get_character_voice_asset_service,
)
from ...services.character_drama3_voice_service import (
    DRAMA3_SAMPLE_RATE,
    Drama3Error,
    get_drama3_voice_service,
)
from ...audio.wasapi_loopback_recorder import (
    NO_LOOPBACK_DEVICES_MESSAGE,
    REASON_NO_LOOPBACK_DEVICES,
    CaptureNotFoundError,
    WasapiLoopbackError,
    WasapiLoopbackRecorder,
)
from ...tts.irodori_config import (
    IRODORI_MODEL_V5_SMALL,
    resolve_irodori_checkpoint,
)
from .schemas import VoiceAssetOrderRequest, VoiceCaptureStartRequest, VoicePreviewRequest

logger = logging.getLogger(__name__)


def _drama3_sample_rate(audio: bytes) -> int:
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            return int(wav.getframerate())
    except (OSError, wave.Error, EOFError, ValueError):
        return DRAMA3_SAMPLE_RATE


async def _read_upload_bounded(file: UploadFile, *, max_bytes: int = MAX_ASSET_BYTES) -> bytes:
    """UploadFile を上限+1 byte まで読み、過大な body を早期拒否する。

    ``UploadFile.read()`` の無制限呼び出しは service 層の検証に到達する前に
    大きなメモリ確保を起こすため、multipart upload は chunk 読み込みにする。
    呼び出し側が所有する UploadFile は、成功/失敗を問わずここで close する。
    """

    limit = max(1, int(max_bytes))
    chunks: list[bytes] = []
    total = 0
    try:
        while total <= limit:
            chunk = await file.read(min(1024 * 1024, limit + 1 - total))
            if not chunk:
                break
            payload = bytes(chunk)
            total += len(payload)
            if total > limit:
                raise CharacterVoiceAssetError(
                    f"音声ファイルが大きすぎます（上限 {limit} bytes）",
                    status_code=413,
                )
            chunks.append(payload)
        return b"".join(chunks)
    finally:
        close = getattr(file, "close", None)
        if callable(close):
            result = close()
            if inspect.isawaitable(result):
                await result


def _http_error(exc: Exception) -> HTTPException:
    status = getattr(exc, "status_code", 500)
    detail = getattr(exc, "message", None) or str(exc)
    return HTTPException(status_code=int(status), detail=detail)


def _loopback_devices_payload(
    devices: list[dict[str, Any]],
    *,
    available: bool,
    reason_code: Optional[str] = None,
    reason_message: Optional[str] = None,
) -> dict[str, Any]:
    """PC スピーカー録音デバイス一覧の応答本文。

    録音機能が使えない環境（非 Windows・pyaudiowpatch 未導入・WASAPI 初期化失敗）や
    出力デバイスが 0 件の環境は、サーバー障害ではなく「録音できない」という状態の
    報告なので 5xx にせず、空の一覧と理由コードを 200 で返す。``reason_message`` は
    固定文言のみで、例外の生メッセージは含めない（原因はログに残す）。
    """

    return {
        "success": True,
        "available": available,
        "devices": devices,
        "reason_code": reason_code,
        "reason_message": reason_message,
    }


def _asset_download_filename(metadata: Mapping[str, Any]) -> str:
    """Build a safe, single-extension filename for an inline WAV response.

    ``display_name`` is user-controlled metadata (and older records may not
    have gone through the current cleaner), so strip path/control characters
    before handing it to Starlette's ``FileResponse``.  The endpoint serves
    canonical WAV data regardless of the original display name; do not append
    ``.wav`` a second time when the name already has that suffix.
    """

    raw = str(metadata.get("display_name") or "reference")
    # Treat both separators as path separators so this remains safe when a
    # database created on another platform is served on Windows/Linux.
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(
        "_" if ord(char) < 0x20 or char in {'"', "\x7f"} else char
        for char in name
    ).strip(" .")
    if not name:
        name = "reference"
    # Collapse accidental repeated suffixes from legacy/UI metadata before
    # ensuring exactly one canonical extension.
    while name.lower().endswith(".wav.wav"):
        name = name[:-4]
    if not name.lower().endswith(".wav"):
        name += ".wav"
    if len(name) > 200:
        name = name[:-4][:196] + ".wav"
    return name


async def _call_nonblocking(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """同期モデル推論をイベントループ外で実行する。"""

    def invoke() -> Any:
        value = function(*args, **kwargs)
        if inspect.isawaitable(value):
            # The coroutine is created and consumed in the worker thread, so
            # model loading/inference cannot monopolize the request loop.
            return asyncio.run(value)
        return value

    return await asyncio.to_thread(invoke)


def _manager_from_app(app_instance: Any) -> Any:
    if app_instance is None:
        return None
    for attr in ("tts_manager", "voice_tts_manager", "voice_chat_mode"):
        candidate = getattr(app_instance, attr, None)
        if attr == "voice_chat_mode":
            candidate = getattr(candidate, "tts_manager", None)
        if candidate is not None:
            return candidate
    return None


def _tts_config_from_app(app_instance: Any) -> Any:
    """WebChatServer/Config の形を TTSManager が受け取れる形へ寄せる。"""

    config = getattr(app_instance, "config", None)
    nested = getattr(config, "config", None)
    if nested is not None:
        config = nested
    if isinstance(config, Mapping) or callable(getattr(config, "get", None)):
        return config
    return {}


async def _resolve_irodori_engine(
    app_instance: Any,
    *,
    checkpoint: Optional[str] = None,
    checkpoint_is_explicit: Optional[bool] = None,
    preview_state: Optional[dict[str, Any]] = None,
    init_lock: Optional[asyncio.Lock] = None,
) -> Any:
    """既存 live engine を優先し、専用 manager を遅延初期化する。

    WebChatServer は通常 TTSManager を直接保持しない。試聴だけの専用
    manager を用意し、live manager の ``current_engine`` を変更しない。
    ``preview_state`` と ``init_lock`` は router closure から渡され、同時
    リクエストによる重複モデル初期化を防ぐ。
    """

    if checkpoint_is_explicit is None:
        checkpoint_is_explicit = checkpoint is not None

    # Always derive an effective checkpoint for preview cache identity.  A
    # missing character selector must not inherit a stale v3 preview engine;
    # app-level explicit settings (including legacy v3) still win, otherwise
    # the shared resolver returns the v4.1 default.
    if checkpoint is None:
        app_config = _tts_config_from_app(app_instance)
        global_irodori = {}
        if isinstance(app_config, Mapping):
            tts_settings = app_config.get("tts_settings", {})
            if isinstance(tts_settings, Mapping):
                candidate = tts_settings.get("irodori_tts", {})
                if isinstance(candidate, Mapping):
                    global_irodori = candidate
        checkpoint = resolve_irodori_checkpoint({}, fallback_settings=global_irodori)

    live_manager = _manager_from_app(app_instance)
    live_engines = getattr(live_manager, "engines", None)
    live_engine = (
        live_engines.get("irodori_tts")
        if isinstance(live_engines, Mapping)
        else None
    )
    live_checkpoint = getattr(live_engine, "hf_checkpoint", None) if live_engine is not None else None
    if live_engine is not None and (
        (isinstance(live_checkpoint, str) and live_checkpoint.strip() == checkpoint)
        # A legacy live adapter may not expose checkpoint metadata.  Preserve
        # its historical reuse only for an implicitly resolved default; a
        # selector/local/legacy explicit request must be verified strictly.
        or (not checkpoint_is_explicit and not isinstance(live_checkpoint, str))
    ):
        if preview_state is not None:
            preview_state["live_manager"] = live_manager
        return live_engine

    state = preview_state if preview_state is not None else {}
    lock = init_lock or asyncio.Lock()
    async with lock:
        manager = state.get("manager")
        if manager is None:
            try:
                from ...tts.manager import TTSManager

                manager = TTSManager(_tts_config_from_app(app_instance))
                state["manager"] = manager
            except Exception:
                logger.exception("Irodori 試聴用 TTSManager の初期化に失敗しました")
                return None

        engines = getattr(manager, "engines", None)
        cache = state.setdefault("engines_by_checkpoint", {})
        cache_key = checkpoint
        engine = cache.get(cache_key) if isinstance(cache, Mapping) else None
        if engine is None:
            engine = engines.get("irodori_tts") if isinstance(engines, Mapping) else None
            existing_checkpoint = getattr(engine, "hf_checkpoint", None)
            if not isinstance(existing_checkpoint, str) or existing_checkpoint.strip() != checkpoint:
                engine = None
        if engine is not None:
            if isinstance(cache, dict):
                cache[cache_key] = engine
            return engine

        creator = getattr(manager, "create_irodori_tts_engine", None)
        if not callable(creator):
            return None
        try:
            try:
                engine = await _call_nonblocking(creator, hf_checkpoint=checkpoint)
            except TypeError:
                # Older test/integration managers did not yet expose the
                # keyword.  They may still be used when their engine does not
                # advertise a checkpoint; a known mismatch is never accepted.
                engine = await _call_nonblocking(creator)
                actual = getattr(engine, "hf_checkpoint", None)
                if not isinstance(actual, str) or actual.strip() != checkpoint:
                    # Keep compatibility for a legacy adapter only when this
                    # was an implicit default and no checkpoint identity is
                    # available. Explicit model requests must fail closed.
                    if checkpoint_is_explicit or isinstance(actual, str):
                        return None
            actual = getattr(engine, "hf_checkpoint", None)
            if not isinstance(actual, str) or actual.strip() != checkpoint:
                # Unknown legacy adapters are tolerated only for the implicit
                # default; a known checkpoint mismatch is always rejected.
                if checkpoint_is_explicit or isinstance(actual, str):
                    return None
        except Exception:
            logger.exception("Irodori-TTS エンジンの試聴初期化に失敗しました")
            return None
        if engine is None:
            return None
        register = getattr(manager, "register_engine", None)
        if callable(register):
            register("irodori_tts", engine)
        if isinstance(cache, dict):
            cache[cache_key] = engine
        # This is an isolated preview manager.  Changing its current_engine is
        # safe and allows the manager fallback branch below; never call
        # set_engine on the live manager.
        setter = getattr(manager, "set_engine", None)
        if callable(setter):
            try:
                setter("irodori_tts")
            except Exception:
                logger.debug("Irodori preview manager の engine 切替に失敗", exc_info=True)
        return engine


def _register_recorder_shutdown(app_instance: Any, recorder: Any) -> None:
    """WebChatServer lifespan の shutdown queue に recorder cleanup を登録。"""

    if app_instance is None:
        return
    shutdown_tasks = getattr(app_instance, "_shutdown_background_tasks", None)
    if not isinstance(shutdown_tasks, list):
        return
    registered = getattr(app_instance, "_aoitalk_voice_recorder_shutdowns", None)
    if not isinstance(registered, set):
        registered = set()
        try:
            setattr(app_instance, "_aoitalk_voice_recorder_shutdowns", registered)
        except Exception:
            return
    recorder_key = id(recorder)
    if recorder_key in registered:
        return

    async def shutdown_recorder() -> None:
        # shutdown() joins the worker and removes partial files; do not block
        # the server's lifespan event loop while doing so.
        result = await asyncio.to_thread(recorder.shutdown)
        if inspect.isawaitable(result):
            await result

    shutdown_tasks.append(shutdown_recorder)
    registered.add(recorder_key)


def build_character_voice_router(
    app_instance: Any = None,
    require_auth: Optional[Callable[..., Any]] = None,
    *,
    service: Optional[CharacterVoiceAssetService] = None,
    recorder: Optional[WasapiLoopbackRecorder] = None,
) -> Operations:
    """キャラクター管理配下の音声資産ルーターを構築する。

    ``build_character_voice_router(require_auth)`` という旧テスト向けの
    1引数呼び出しも受理する。
    """

    if require_auth is None and callable(app_instance):
        require_auth = app_instance
        app_instance = None
    if require_auth is None:
        async def require_auth(_request: Any) -> None:  # type: ignore[no-redef]
            return None

    asset_service = service or get_character_voice_asset_service()
    if recorder is None and app_instance is not None:
        # Reuse one recorder when the ECC router is assembled more than once;
        # this also makes shutdown hook registration idempotent.
        recorder = getattr(app_instance, "_aoitalk_voice_loopback_recorder", None)
    loopback = recorder or WasapiLoopbackRecorder()
    if recorder is None and app_instance is not None:
        try:
            setattr(app_instance, "_aoitalk_voice_loopback_recorder", loopback)
        except Exception:
            pass
    _register_recorder_shutdown(app_instance, loopback)
    router = Operations(prefix="/api/characters/manage", tags=["character-voice"])
    captures: dict[str, str] = {}
    finalized_captures: dict[str, dict[str, Any]] = {}
    finalize_lock = asyncio.Lock()
    preview_state: dict[str, Any] = {}
    preview_init_lock = asyncio.Lock()
    # 直近に WARNING を出した「録音デバイスを使えない理由」。同じ理由では
    # リクエストごとに WARNING を出さず、理由が変わった時と復旧時だけ記録する。
    device_report: dict[str, Any] = {"signature": None}
    drama3_service = get_drama3_voice_service(app_instance)
    # request_id cancellation is scoped to the authenticated principal and
    # character.  The runtime service itself tracks the task; this registry
    # prevents a different character/user from cancelling a colliding id.
    drama3_request_scopes: dict[str, tuple[str, Optional[str]]] = {}

    def _voice_asset_key(value: Any) -> str:
        key = str(value or IRODORI_ASSET_KEY).strip()
        if key not in {IRODORI_ASSET_KEY, DRAMA3_ASSET_KEY}:
            raise HTTPException(status_code=422, detail="参照音声の種類が不正です")
        return key

    def _ensure_voice_asset_feature(key: str) -> None:
        if key == DRAMA3_ASSET_KEY and not Features.tts_output():
            raise HTTPException(status_code=403, detail="このサーバーではDrama3読み上げが無効です。")

    async def _principal_for_request(request: Optional[Request]) -> str:
        if request is None or app_instance is None:
            return "default_user"
        getter = getattr(app_instance, "_get_user_info_from_request", None)
        if not callable(getter):
            return "default_user"
        try:
            result = getter(request)
            if inspect.isawaitable(result):
                result = await result
            if isinstance(result, Mapping) and result.get("id"):
                return str(result["id"])
            raise HTTPException(status_code=401, detail="Unauthorized")
        except HTTPException:
            raise
        except Exception:
            logger.debug("Drama3 操作のprincipal取得に失敗", exc_info=True)
            raise HTTPException(status_code=503, detail="認証主体を確認できません")

    async def _drama3_reference_payload(
        character_id: str,
        asset_ids: Optional[list[str]],
    ) -> list[dict[str, str]]:
        """Resolve only transcript-bearing Drama3 assets for this character."""

        if callable(getattr(asset_service, "list_drama3_assets", None)):
            listing = await asset_service.list_drama3_assets(character_id)
        else:
            listing = await asset_service.list_assets(character_id, asset_key=DRAMA3_ASSET_KEY)
        items = listing.get("assets", []) if isinstance(listing, Mapping) else []
        by_id = {
            str(item.get("id")): item
            for item in items
            if isinstance(item, Mapping) and item.get("id")
        }
        selected = list(by_id) if asset_ids is None else asset_ids
        refs: list[dict[str, str]] = []
        for raw_id in selected:
            asset_id = str(raw_id)
            item = by_id.get(asset_id)
            if item is None:
                raise CharacterVoiceAssetNotFoundError(asset_id)
            transcript = item.get("transcript")
            if not isinstance(transcript, str) or not transcript.strip():
                raise CharacterVoiceAssetError(
                    f"Drama3 参照音声の文字起こしがありません: {asset_id}",
                    status_code=422,
                )
            if callable(getattr(asset_service, "resolve_drama3_asset_path", None)):
                path = await asset_service.resolve_drama3_asset_path(character_id, asset_id)
            else:
                path = await asset_service.resolve_asset_path(
                    character_id,
                    asset_id,
                    asset_key=DRAMA3_ASSET_KEY,
                )
            refs.append({"path": str(path), "transcript": transcript})
        return refs

    async def _await_drama3_with_disconnect(
        http_request: Request,
        synthesis: asyncio.Task[Any],
        operation_id: str,
    ) -> Any:
        async def watch_disconnect() -> bool:
            while True:
                try:
                    if await http_request.is_disconnected():
                        return True
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return False
                await asyncio.sleep(0.05)

        watcher = asyncio.create_task(watch_disconnect())
        try:
            done, _pending = await asyncio.wait(
                {synthesis, watcher},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if watcher in done and watcher.result():
                await drama3_service.cancel(operation_id)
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

    def _report_devices_state(signature: Optional[tuple[str, str]], *, exc: Optional[BaseException] = None) -> None:
        if device_report["signature"] == signature:
            return
        previous = device_report["signature"]
        device_report["signature"] = signature
        if signature is None:
            logger.info("PCスピーカー録音デバイスの列挙が復旧しました（前回の理由: %s）", previous[0])
            return
        code, text = signature
        logger.warning(
            "PCスピーカー録音デバイスを利用できません reason=%s: %s",
            code,
            text,
            exc_info=exc if exc is not None and exc.__cause__ is not None else None,
        )

    @router.get("/{character_id}/voice-assets")
    async def list_voice_assets(
        character_id: str,
        asset_key: str = Query(IRODORI_ASSET_KEY),
        _=Depends(require_auth),
    ):
        try:
            key = _voice_asset_key(asset_key)
            _ensure_voice_asset_feature(key)
            if key == DRAMA3_ASSET_KEY and callable(getattr(asset_service, "list_drama3_assets", None)):
                listing = await asset_service.list_drama3_assets(character_id)
            else:
                listing = await asset_service.list_assets(character_id, asset_key=key) if key != IRODORI_ASSET_KEY else await asset_service.list_assets(character_id)
            return JSONResponse(content={"success": True, **listing})
        except HTTPException:
            raise
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("参照音声一覧取得エラー")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/{character_id}/voice-assets")
    async def upload_voice_asset(
        character_id: str,
        file: UploadFile = File(...),
        display_name: Optional[str] = Form(None),
        transcript: Optional[str] = Form(None),
        asset_key: str = Form(IRODORI_ASSET_KEY),
        _=Depends(require_auth),
    ):
        try:
            key = _voice_asset_key(asset_key)
            _ensure_voice_asset_feature(key)
            if key == DRAMA3_ASSET_KEY and (not isinstance(transcript, str) or not transcript.strip()):
                raise CharacterVoiceAssetError(
                    "Drama3 の参照音声には文字起こしが必要です",
                    status_code=422,
                )
            content = await _read_upload_bounded(file)
            if key == DRAMA3_ASSET_KEY and callable(getattr(asset_service, "add_drama3_asset", None)):
                metadata = await asset_service.add_drama3_asset(
                    character_id,
                    content,
                    filename=file.filename or "reference.wav",
                    display_name=display_name,
                    source_kind="upload",
                    transcript=transcript or "",
                )
            elif key == DRAMA3_ASSET_KEY:
                metadata = await asset_service.add_asset(
                    character_id,
                    content,
                    filename=file.filename or "reference.wav",
                    display_name=display_name,
                    source_kind="upload",
                    asset_key=key,
                    transcript=transcript or "",
                )
            else:
                metadata = await asset_service.add_asset(
                    character_id,
                    content,
                    filename=file.filename or "reference.wav",
                    display_name=display_name,
                    source_kind="upload",
                )
            return JSONResponse(content={"success": True, "asset": metadata}, status_code=201)
        except HTTPException:
            raise
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("参照音声アップロードエラー")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    async def _voice_asset_response(
        character_id: str,
        asset_id: str,
        *,
        asset_key: str = IRODORI_ASSET_KEY,
    ) -> Response:
        try:
            key = _voice_asset_key(asset_key)
            _ensure_voice_asset_feature(key)
            if key == DRAMA3_ASSET_KEY and callable(getattr(asset_service, "get_drama3_asset", None)):
                metadata = await asset_service.get_drama3_asset(character_id, asset_id)
                path = await asset_service.resolve_drama3_asset_path(character_id, asset_id)
            elif key == DRAMA3_ASSET_KEY:
                metadata = await asset_service.get_asset(character_id, asset_id, asset_key=key)
                path = await asset_service.resolve_asset_path(character_id, asset_id, asset_key=key)
            else:
                metadata = await asset_service.get_asset(character_id, asset_id)
                path = await asset_service.resolve_asset_path(character_id, asset_id)
            return FileResponse(
                path,
                media_type="audio/wav",
                filename=_asset_download_filename(metadata),
                content_disposition_type="inline",
                headers={
                    # User recordings are privacy-sensitive; prevent browser
                    # and intermediary caches from retaining them.
                    "Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        except HTTPException:
            raise
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("参照音声取得エラー")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/{character_id}/voice-assets/{asset_id}/content")
    async def get_voice_asset_content(
        character_id: str,
        asset_id: str,
        asset_key: str = Query(IRODORI_ASSET_KEY),
        _=Depends(require_auth),
    ):
        return await _voice_asset_response(character_id, asset_id, asset_key=asset_key)

    @router.get("/{character_id}/voice-assets/{asset_id}")
    async def get_voice_asset(
        character_id: str,
        asset_id: str,
        asset_key: str = Query(IRODORI_ASSET_KEY),
        _=Depends(require_auth),
    ):
        return await _voice_asset_response(character_id, asset_id, asset_key=asset_key)

    @router.delete("/{character_id}/voice-assets/{asset_id}")
    async def delete_voice_asset(
        character_id: str,
        asset_id: str,
        asset_key: str = Query(IRODORI_ASSET_KEY),
        _=Depends(require_auth),
    ):
        try:
            key = _voice_asset_key(asset_key)
            _ensure_voice_asset_feature(key)
            if key == DRAMA3_ASSET_KEY and callable(getattr(asset_service, "delete_drama3_asset", None)):
                removed = await asset_service.delete_drama3_asset(character_id, asset_id)
            elif key == DRAMA3_ASSET_KEY:
                removed = await asset_service.delete_asset(character_id, asset_id, asset_key=key)
            else:
                removed = await asset_service.delete_asset(character_id, asset_id)
            return JSONResponse(content={"success": True, "asset": removed})
        except HTTPException:
            raise
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("参照音声削除エラー")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.patch("/{character_id}/voice-assets/order")
    async def reorder_voice_assets(
        character_id: str,
        request: VoiceAssetOrderRequest,
        _=Depends(require_auth),
    ):
        try:
            key = _voice_asset_key(request.asset_key)
            _ensure_voice_asset_feature(key)
            if key == DRAMA3_ASSET_KEY and len(request.asset_ids) > MAX_DRAMA3_REFERENCE_ASSETS:
                raise CharacterVoiceAssetError(
                    f"Drama3 参照音声は{MAX_DRAMA3_REFERENCE_ASSETS}件以内にしてください",
                    status_code=422,
                )
            if key == DRAMA3_ASSET_KEY and callable(getattr(asset_service, "reorder_drama3_assets", None)):
                assets = await asset_service.reorder_drama3_assets(character_id, request.asset_ids)
            elif key == DRAMA3_ASSET_KEY:
                assets = await asset_service.reorder_assets(character_id, request.asset_ids, asset_key=key)
            else:
                assets = await asset_service.reorder_assets(character_id, request.asset_ids)
            return JSONResponse(content={"success": True, "assets": assets})
        except HTTPException:
            raise
        except CharacterVoiceAssetError as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("参照音声順序変更エラー")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/{character_id}/voice-assets/devices")
    async def list_loopback_devices(character_id: str, _=Depends(require_auth)):
        try:
            # Device enumeration is exposed under a character URL but must not
            # allow probing/recording for an arbitrary fake character.
            await get_character(character_id)
            devices = await asyncio.to_thread(loopback.list_devices)
        except CharacterNotFoundError as exc:
            raise _http_error(exc) from exc
        except WasapiLoopbackError as exc:
            # 録音機能が使えない環境。画面を壊す 5xx（詳細は http_errors が落とす）
            # ではなく、空の一覧 + 理由コードで返す。原因は理由が変わった時だけ記録。
            _report_devices_state((exc.code, str(exc)), exc=exc)
            return JSONResponse(
                content=_loopback_devices_payload(
                    [],
                    available=False,
                    reason_code=exc.code,
                    reason_message=exc.message,
                )
            )
        except Exception as exc:
            logger.exception("WASAPIデバイス一覧取得エラー")
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if not devices:
            _report_devices_state((REASON_NO_LOOPBACK_DEVICES, NO_LOOPBACK_DEVICES_MESSAGE))
            return JSONResponse(
                content=_loopback_devices_payload(
                    [],
                    available=True,
                    reason_code=REASON_NO_LOOPBACK_DEVICES,
                    reason_message=NO_LOOPBACK_DEVICES_MESSAGE,
                )
            )
        _report_devices_state(None)
        return JSONResponse(content=_loopback_devices_payload(devices, available=True))

    @router.post("/{character_id}/voice-assets/capture/start")
    async def start_loopback_capture(
        character_id: str,
        request: VoiceCaptureStartRequest = Body(default=VoiceCaptureStartRequest()),
        _=Depends(require_auth),
    ):
        try:
            await get_character(character_id)
            result = await asyncio.to_thread(
                loopback.start,
                request.device_index,
                device_id=request.device_id,
                character_id=character_id,
            )
            captures[result["capture_id"]] = character_id
            return JSONResponse(content={"success": True, "capture": result}, status_code=201)
        except CharacterNotFoundError as exc:
            raise _http_error(exc) from exc
        except WasapiLoopbackError as exc:
            if exc.status_code >= 500:
                # 5xx の detail は http_errors が落とすため、原因はここで記録する。
                logger.warning("WASAPI録音を開始できません reason=%s: %s", exc.code, exc)
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("WASAPI録音開始エラー")
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    async def _finalize_capture(capture_id: str) -> Optional[dict[str, Any]]:
        character_id = captures.get(capture_id)
        if not character_id:
            raise CaptureNotFoundError(capture_id)
        if capture_id in finalized_captures:
            return finalized_captures[capture_id]
        async with finalize_lock:
            if capture_id in finalized_captures:
                return finalized_captures[capture_id]
            status = await asyncio.to_thread(loopback.get_status, capture_id)
            if status.get("status") != "ready":
                return None
            path = await asyncio.to_thread(loopback.take_output, capture_id)
            try:
                asset = await asset_service.add_asset_from_file(
                    character_id,
                    path,
                    display_name=f"PCスピーカー録音 {capture_id[:8]}",
                    source_kind="wasapi_loopback",
                )
            finally:
                loopback.cleanup_capture(capture_id)
            finalized_captures[capture_id] = asset
            return asset

    @router.post("/{character_id}/voice-assets/capture/{capture_id}/stop")
    async def stop_loopback_capture(character_id: str, capture_id: str, _=Depends(require_auth)):
        if captures.get(capture_id) != character_id:
            raise HTTPException(status_code=404, detail="録音が見つかりません")
        try:
            status = await asyncio.to_thread(loopback.stop, capture_id, wait=True)
            asset = await _finalize_capture(capture_id)
            return JSONResponse(content={"success": True, "capture": status, "asset": asset})
        except (WasapiLoopbackError, CharacterVoiceAssetError) as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("WASAPI録音停止エラー")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/{character_id}/voice-assets/capture/{capture_id}")
    async def get_loopback_capture_status(character_id: str, capture_id: str, _=Depends(require_auth)):
        if captures.get(capture_id) != character_id:
            raise HTTPException(status_code=404, detail="録音が見つかりません")
        try:
            status = await asyncio.to_thread(loopback.get_status, capture_id)
            asset = await _finalize_capture(capture_id)
            return JSONResponse(content={"success": True, "capture": status, "asset": asset})
        except (WasapiLoopbackError, CharacterVoiceAssetError) as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("WASAPI録音状態取得エラー")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/{character_id}/voice-assets/preview")
    async def preview_voice(
        character_id: str,
        request: VoicePreviewRequest,
        http_request: Request,
        asset_key: str = Query(IRODORI_ASSET_KEY),
        _=Depends(require_auth),
    ):
        raw_text = str(request.text or "")
        if not raw_text.strip():
            raise HTTPException(status_code=400, detail="試聴テキストを入力してください")
        is_drama3 = str(request.engine or "").strip().casefold() == "drama3_tts" or _voice_asset_key(asset_key) == DRAMA3_ASSET_KEY
        text = raw_text if is_drama3 else raw_text.strip()
        if is_drama3:
            if not Features.tts_output():
                raise HTTPException(status_code=403, detail="このサーバーでは読み上げが無効です。")
            try:
                character = await get_character(character_id)
                parameters = character.get("voice_parameters") or {}
                if not isinstance(parameters, dict):
                    parameters = {}
                references = await _drama3_reference_payload(
                    character_id,
                    request.reference_asset_ids,
                )
                overrides = {
                    key: value
                    for key, value in {
                        "model": request.model,
                        "voice": request.voice,
                        "emotion": request.emotion,
                        "seed": request.seed,
                        "temperature": request.temperature,
                        "top_k": request.top_k,
                        "top_p": request.top_p,
                    }.items()
                    if value is not None
                }
                selected_voice = overrides.get("voice", parameters.get("drama3_voice", "none"))
                if request.reference_asset_ids and str(selected_voice or "none").strip().casefold() != "none":
                    raise HTTPException(
                        status_code=422,
                        detail="Drama3 の voice.gguf と明示的な参照音声は同時に指定できません",
                    )
                operation_id = str(request.request_id or uuid.uuid4())
                principal = await _principal_for_request(http_request)
                existing_scope = drama3_request_scopes.get(operation_id)
                scope = (principal, character_id)
                if existing_scope is not None:
                    raise HTTPException(status_code=409, detail="Drama3 request_id は既に使用中です")
                drama3_request_scopes[operation_id] = scope
                synthesis = asyncio.create_task(
                    drama3_service.synthesize(
                        text,
                        parameters,
                        reference_wavs=references,
                        overrides=overrides,
                        response_format=request.response_format,
                        request_id=operation_id,
                    )
                )
                try:
                    _operation_id, audio = await _await_drama3_with_disconnect(
                        http_request,
                        synthesis,
                        operation_id,
                    )
                finally:
                    if drama3_request_scopes.get(operation_id) == scope:
                        drama3_request_scopes.pop(operation_id, None)
                return Response(
                    content=audio,
                    media_type="audio/wav",
                    headers={
                        "X-Sample-Rate": str(_drama3_sample_rate(bytes(audio))),
                        "X-Request-ID": operation_id,
                        "Cache-Control": "no-store",
                    },
                )
            except HTTPException:
                raise
            except (Drama3Error, CharacterVoiceAssetError, CharacterNotFoundError) as exc:
                raise _http_error(exc) from exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Drama3試聴生成エラー")
                raise HTTPException(status_code=502, detail="Drama3試聴の生成に失敗しました") from exc
        try:
            character = await get_character(character_id)
            parameters = character.get("voice_parameters") or {}
            if not isinstance(parameters, dict):
                parameters = {}
            # Resolve the same character selector/checkpoint contract used by
            # normal TTS.  ``irodori_model`` is intentionally request-local so
            # an unsaved UI edit can be previewed without changing the DB.
            preview_settings = dict(parameters)
            if request.irodori_model is not None:
                preview_settings["irodori_model"] = request.irodori_model
            app_config = _tts_config_from_app(app_instance)
            global_irodori = {}
            if isinstance(app_config, Mapping):
                tts_settings = app_config.get("tts_settings", {})
                if isinstance(tts_settings, Mapping):
                    candidate = tts_settings.get("irodori_tts", {})
                    if isinstance(candidate, Mapping):
                        global_irodori = candidate
            has_explicit_checkpoint = any(
                key in preview_settings
                for key in ("irodori_model", "hf_checkpoint", "voice_design_checkpoint")
            ) or any(
                key in global_irodori
                for key in ("hf_checkpoint", "voice_design_checkpoint", "irodori_model")
            )
            # An explicit empty list is a request-local no-reference audition.
            # A saved Voice Design profile also leaves existing assets intact
            # but inactive while the caption is selected.
            voice_caption = request.voice_caption if request.voice_caption is not None else parameters.get("voice_caption")
            style_caption = request.style_caption if request.style_caption is not None else parameters.get("style_caption")
            design_preview = request.reference_asset_ids == [] and bool(str(voice_caption or "").strip())
            saved_design = parameters.get("no_ref") is True and bool(str(voice_caption or "").strip())
            if design_preview or saved_design:
                if not Features.tts_output():
                    raise HTTPException(status_code=403, detail="このサーバーでは読み上げが無効です。")
                if request.irodori_model is not None and request.irodori_model != IRODORI_MODEL_V5_SMALL:
                    raise HTTPException(status_code=422, detail="Voice DesignはIrodori v5 Small RFを使用してください。")
                if design_preview and (len(text) > 1000 or len(str(voice_caption or "")) > 1000 or len(str(style_caption or "")) > 1000):
                    raise HTTPException(status_code=422, detail="Voice Designの入力は各1000文字以内です。")
            if design_preview:
                # Never edit the persisted character to audition a candidate.
                preview_settings.update(
                    no_ref=True, voice_caption=voice_caption, irodori_model=IRODORI_MODEL_V5_SMALL
                )
                has_explicit_checkpoint = True
            checkpoint = resolve_irodori_checkpoint(
                preview_settings,
                fallback_settings=global_irodori,
            )
            records = [] if design_preview or saved_design else (parameters.get("irodori_reference_assets") or [])
            seed = request.seed if request.seed is not None else parameters.get("seed")
            ref_wavs: list[str] = []
            for record in records if isinstance(records, list) else []:
                asset_id = str(record.get("id") or "") if isinstance(record, dict) else ""
                if asset_id:
                    ref_wavs.append(str(await asset_service.resolve_asset_path(character_id, asset_id)))
            caption = request.caption if request.caption is not None else parameters.get("caption")
            caption = None if caption is None else str(caption)
            engine = await _resolve_irodori_engine(
                app_instance,
                checkpoint=checkpoint,
                checkpoint_is_explicit=has_explicit_checkpoint,
                preview_state=preview_state,
                init_lock=preview_init_lock,
            )
            # A live manager may be serving another engine.  It is safe to
            # reuse its Irodori engine above, but never call its generic
            # ``synthesize`` fallback (which could change/route normal
            # conversation audio) when preview initialization failed.  Only
            # the isolated, cached preview manager may be used here.
            manager = preview_state.get("manager")
            if engine is not None and callable(getattr(engine, "synthesize", None)):
                audio = await _call_nonblocking(
                    engine.synthesize,
                    text,
                    character_name=character.get("name") or character.get("slug"),
                    ref_wavs=ref_wavs or None,
                    # Old adapters accept ``ref_wav``; v4 adapters consume
                    # ``ref_wavs``.  Passing both keeps the transition smooth.
                    ref_wav=ref_wavs[0] if ref_wavs else None,
                    caption=caption,
                    **({key: value for key, value in {
                        "voice_caption": voice_caption,
                        "style_caption": style_caption,
                        "seed": seed,
                    }.items() if value is not None}),
                    no_ref=not bool(ref_wavs),
                    irodori_model=request.irodori_model,
                )
            elif manager is not None and callable(getattr(manager, "synthesize", None)):
                audio = await _call_nonblocking(
                    manager.synthesize,
                    text,
                    character_name=character.get("name") or character.get("slug"),
                    ref_wavs=ref_wavs or None,
                    ref_wav=ref_wavs[0] if ref_wavs else None,
                    caption=caption,
                    **({key: value for key, value in {
                        "voice_caption": voice_caption,
                        "style_caption": style_caption,
                        "seed": seed,
                    }.items() if value is not None}),
                    no_ref=not bool(ref_wavs),
                    irodori_model=request.irodori_model,
                )
            else:
                raise HTTPException(status_code=503, detail="Irodori-TTSエンジンが利用できません")
            if not audio:
                raise HTTPException(status_code=503, detail="Irodori-TTS試聴の生成に失敗しました")
            return Response(
                content=bytes(audio), media_type="audio/wav", headers={"Cache-Control": "no-store"}
            )
        except HTTPException:
            raise
        except (CharacterVoiceAssetError, CharacterNotFoundError) as exc:
            raise _http_error(exc) from exc
        except Exception as exc:
            logger.exception("Irodori試聴生成エラー")
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/{character_id}/voice-assets/preview/cancel/{request_id}")
    async def cancel_drama3_preview(
        character_id: str,
        request_id: str,
        http_request: Request,
        _=Depends(require_auth),
    ):
        if not Features.tts_output():
            raise HTTPException(status_code=403, detail="このサーバーでは読み上げが無効です。")
        principal = await _principal_for_request(http_request)
        scope = drama3_request_scopes.get(str(request_id))
        if scope is None or scope != (principal, character_id):
            raise HTTPException(status_code=404, detail="Drama3試聴が見つかりません")
        cancelled = await drama3_service.cancel(str(request_id))
        return {"success": True, "request_id": str(request_id), "cancelled": cancelled}

    # Starlette checks routes in declaration order.  Put fixed suffixes (order,
    # devices, preview, capture/start) before ``/{asset_id}`` so a GET for
    # ``devices`` is not interpreted as an asset id.
    router.routes.sort(key=lambda route: route.path.count("{"))
    return router


__all__ = ["build_character_voice_router"]
