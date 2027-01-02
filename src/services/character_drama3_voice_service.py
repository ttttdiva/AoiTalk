"""Character-scoped orchestration for the external Drama3 TTS service.

The canonical URL, model/voice validation, request payload and PCM/WAV
handling live in ``src.tts.drama3_config`` and
``src.tts.engines.drama3_tts_engine``.  This module only resolves a character's
saved settings/reference assets, handles unsaved preview overrides, and tracks
request-id cancellation.  It never unloads the external service implicitly.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path, PureWindowsPath
from typing import Any

from ..tts.drama3_config import (
    DRAMA3_SAMPLE_RATE,
    drama3_settings_from_config,
    normalize_drama3_character_settings,
    normalize_drama3_reference_wavs,
    normalize_drama3_response_format,
    normalize_drama3_settings,
)
from ..tts.engines.drama3_tts_engine import Drama3TTSError, Drama3TTSEngine

logger = logging.getLogger(__name__)


def _voice_file_exists(value: Any) -> bool:
    text = str(value or "")
    try:
        path = Path(text)
        if not path.is_absolute() and PureWindowsPath(text).is_absolute():
            # On a non-Windows test host a Windows path cannot be stat'ed, but
            # Windows production requests are checked by the runtime service.
            return True
        return path.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


class Drama3Error(Exception):
    """Bounded application-facing Drama3 error."""

    def __init__(self, message: str, status_code: int = 503, *, code: str = "drama3_error"):
        super().__init__(message)
        self.message = message
        self.status_code = int(status_code)
        self.code = code


Drama3RuntimeError = Drama3Error


class Drama3VoiceService:
    """Resolve one initialized Drama3 engine and track cancellable previews."""

    def __init__(self, runtime: Any | None = None, *, config: Any = None) -> None:
        self.runtime = runtime
        self.config = config
        self._pending: dict[str, asyncio.Task[Any]] = {}
        self._pending_lock = asyncio.Lock()
        self._engine: Any | None = None
        self._engine_config_signature: tuple[tuple[str, str], ...] | None = None
        self._engine_lock = asyncio.Lock()

    def _config_signature(self) -> tuple[tuple[str, str], ...] | None:
        if self.runtime is not None or self.config is None:
            return None
        settings = drama3_settings_from_config(self.config)
        try:
            normalize_drama3_settings(settings)
        except (TypeError, ValueError):
            # Keep invalid settings visible to the normal engine constructor;
            # a changed invalid config must not silently reuse an old client.
            pass
        return tuple(sorted((str(key), repr(value)) for key, value in settings.items()))

    def _status_startup_timeout(self) -> float:
        for candidate in (self._engine, self.runtime):
            if candidate is None:
                continue
            engines = getattr(candidate, "engines", None)
            if isinstance(engines, Mapping) and engines.get("drama3_tts") is not None:
                candidate = engines["drama3_tts"]
            timeout = getattr(candidate, "status_startup_timeout", None)
            if isinstance(timeout, (int, float)) and not isinstance(timeout, bool):
                return max(0.0, float(timeout))
        default_timeout = getattr(Drama3TTSEngine, "DEFAULT_STATUS_STARTUP_TIMEOUT", 6.0)
        return max(0.0, float(default_timeout))

    async def _resolve_engine(
        self,
        *,
        target_model: str | None = None,
        startup_timeout: float | None = None,
    ) -> Any:
        signature = self._config_signature()
        if self._engine is not None and (
            signature is None or signature == self._engine_config_signature
        ):
            return self._engine
        async with self._engine_lock:
            signature = self._config_signature()
            if self._engine is not None and (
                signature is None or signature == self._engine_config_signature
            ):
                return self._engine
            candidate = self.runtime
            # A TTSManager itself is a valid runtime adapter; use its already
            # initialized Drama3 slot when available.
            engines = getattr(candidate, "engines", None)
            if isinstance(engines, Mapping) and engines.get("drama3_tts") is not None:
                candidate = engines["drama3_tts"]
            if candidate is None:
                candidate = Drama3TTSEngine(config=self.config)
            creator = getattr(candidate, "create_drama3_tts_engine", None)
            if callable(creator):
                creator_kwargs: dict[str, Any] = {}
                if target_model is not None:
                    creator_kwargs["target_model"] = target_model
                if startup_timeout is not None:
                    creator_kwargs["startup_timeout"] = startup_timeout
                if creator_kwargs:
                    try:
                        candidate = await creator(**creator_kwargs)
                    except TypeError:
                        if target_model is not None:
                            try:
                                candidate = await creator(target_model=target_model)
                            except TypeError:
                                candidate = await creator()
                        else:
                            candidate = await creator()
                else:
                    candidate = await creator()
            if candidate is None:
                raise Drama3Error("Drama3 runtime が初期化されていません", 503, code="runtime_unavailable")
            initialize = getattr(candidate, "initialize", None)
            if callable(initialize) and not bool(getattr(candidate, "initialized", False)):
                init_kwargs: dict[str, Any] = {}
                if target_model is not None:
                    init_kwargs["target_model"] = target_model
                if startup_timeout is not None:
                    init_kwargs["startup_timeout"] = startup_timeout
                if init_kwargs:
                    try:
                        ready = initialize(**init_kwargs)
                    except TypeError:
                        if target_model is not None:
                            try:
                                ready = initialize(target_model=target_model)
                            except TypeError:
                                ready = initialize()
                        else:
                            ready = initialize()
                else:
                    ready = initialize()
                if inspect.isawaitable(ready):
                    ready = await ready
                if ready is False:
                    raise Drama3Error("Drama3 runtime が利用できません", 503, code="runtime_unavailable")
            self._engine = candidate
            self._engine_config_signature = signature
            return candidate

    async def _invoke(self, text: str, kwargs: Mapping[str, Any]) -> bytes:
        target_model = kwargs.get("model")
        engine = await self._resolve_engine(
            target_model=str(target_model) if isinstance(target_model, str) and target_model else None
        )
        # The engine is the single owner of payload construction, emotion-tag
        # injection, response-format handling and WAV/PCM validation.  Keep
        # the text untouched here.
        result = engine.synthesize(text, **dict(kwargs))
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, (bytes, bytearray, memoryview)):
            raise Drama3Error("Drama3 runtime の音声応答が不正です", 502, code="invalid_audio")
        return bytes(result)

    async def synthesize(
        self,
        text: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        reference_wavs: Sequence[Mapping[str, Any]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        response_format: str = "wav",
        request_id: str | None = None,
    ) -> tuple[str, bytes]:
        try:
            # Asset IDs/metadata are resolved by the API route.  Do not let a
            # client-supplied relative metadata path become a conditioning
            # path; the runtime helper is used only for canonical character
            # scalar settings here.
            scalar_parameters = dict(parameters) if isinstance(parameters, Mapping) else {}
            scalar_parameters.pop("drama3_reference_assets", None)
            persisted = normalize_drama3_character_settings(scalar_parameters)
            request = dict(persisted)
            if isinstance(overrides, Mapping):
                override_scalars = {
                    f"drama3_{key}": value
                    for key, value in overrides.items()
                    if key in {
                        "model",
                        "voice",
                        "emotion",
                        "seed",
                        "temperature",
                        "top_k",
                        "top_p",
                    }
                    and value is not None
                }
                # Validate request-local edits before scheduling an engine
                # task so bad UI input is a 422 rather than a runtime 502.
                normalized_overrides = normalize_drama3_character_settings(override_scalars)
                request.update(normalized_overrides)
                for key in ("model", "voice", "emotion", "seed", "temperature", "top_k", "top_p"):
                    if key in overrides and overrides[key] is not None and key not in normalized_overrides:
                        request[key] = overrides[key]
            request["response_format"] = normalize_drama3_response_format(response_format)
            if reference_wavs is not None:
                # The route has already resolved these paths through the
                # character asset service; the runtime engine remains the
                # single final payload/validation owner.
                request["reference_wavs"] = normalize_drama3_reference_wavs(reference_wavs)
            if request.get("voice") not in (None, "none") and not _voice_file_exists(request["voice"]):
                raise Drama3Error(
                    "Drama3 voice.gguf が見つかりません",
                    422,
                    code="invalid_voice",
                )
            # A selected voice.gguf is an alternative conditioning source, not
            # an additional reference. Preserve saved metadata in the DB but
            # never send both to the runtime.
            if request.get("voice") not in (None, "none"):
                request["reference_wavs"] = []
            task_kwargs = request
        except (Drama3Error, ValueError) as exc:
            if isinstance(exc, Drama3Error):
                raise
            raise Drama3Error(str(exc), 422, code="invalid_payload") from exc
        operation_id = str(request_id or uuid.uuid4())
        async with self._pending_lock:
            previous = self._pending.get(operation_id)
            if previous is not None and not previous.done():
                raise Drama3Error(
                    "Drama3 request_id は既に使用中です",
                    409,
                    code="request_id_conflict",
                )
            task = asyncio.create_task(self._invoke(text, task_kwargs))
            self._pending[operation_id] = task
        try:
            return operation_id, await task
        except Drama3TTSError as exc:
            raise Drama3Error(str(exc), 502, code="runtime_error") from exc
        finally:
            async with self._pending_lock:
                if self._pending.get(operation_id) is task:
                    self._pending.pop(operation_id, None)

    async def cancel(self, request_id: str) -> bool:
        operation_id = str(request_id or "").strip()
        if not operation_id:
            return False
        async with self._pending_lock:
            task = self._pending.get(operation_id)
        if task is None or task.done():
            return False
        # Cancel only this task.  Drama3TTSEngine propagates task cancellation
        # into its httpx request; calling engine.cancel() would stop every
        # caller sharing the process-wide service.
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return True

    async def health(self) -> Mapping[str, Any]:
        started = asyncio.get_running_loop().time()
        initial_budget = self._status_startup_timeout()
        engine = await self._resolve_engine(startup_timeout=initial_budget)
        health = getattr(engine, "health", None)
        if not callable(health):
            raise Drama3Error("Drama3 runtime health API が利用できません", 503, code="runtime_unavailable")
        budget = float(getattr(engine, "status_startup_timeout", initial_budget))
        remaining = max(0.0, budget - (asyncio.get_running_loop().time() - started))
        try:
            try:
                result = health(startup_timeout=remaining)
            except TypeError:
                result = health()
            if inspect.isawaitable(result):
                result = await result
        except (Drama3TTSError, OSError) as exc:
            raise Drama3Error("Drama3 runtime が利用できません", 503, code="runtime_unavailable") from exc
        return result if isinstance(result, Mapping) else {"status": "ok", "result": result}

    async def models(self) -> Mapping[str, Any]:
        started = asyncio.get_running_loop().time()
        initial_budget = self._status_startup_timeout()
        engine = await self._resolve_engine(startup_timeout=initial_budget)
        list_models = getattr(engine, "list_models", None)
        if not callable(list_models):
            raise Drama3Error("Drama3 runtime model API が利用できません", 503, code="runtime_unavailable")
        budget = float(getattr(engine, "status_startup_timeout", initial_budget))
        remaining = max(0.0, budget - (asyncio.get_running_loop().time() - started))
        try:
            try:
                models = list_models(startup_timeout=remaining)
            except TypeError:
                models = list_models()
            if inspect.isawaitable(models):
                models = await models
        except (Drama3TTSError, OSError) as exc:
            raise Drama3Error("Drama3 runtime が利用できません", 503, code="runtime_unavailable") from exc
        if not isinstance(models, (list, tuple)):
            raise Drama3Error("Drama3 runtime models 応答が不正です", 502, code="invalid_runtime_response")
        return {"data": [{"id": str(model)} for model in models]}

    async def unload(self) -> Mapping[str, Any]:
        engine = await self._resolve_engine()
        unload = getattr(engine, "unload", None)
        if not callable(unload):
            raise Drama3Error("Drama3 runtime の明示unloadが利用できません", 503, code="runtime_unavailable")
        result = unload()
        if inspect.isawaitable(result):
            result = await result
        return {"ok": bool(result)}


def get_drama3_voice_service(app_instance: Any = None) -> Drama3VoiceService:
    """Return an app-scoped service using global app/runtime settings only."""

    if app_instance is None:
        return Drama3VoiceService()
    existing = getattr(app_instance, "_aoitalk_drama3_voice_service", None)
    if isinstance(existing, Drama3VoiceService):
        return existing
    runtime = None
    for name in ("tts_manager", "voice_tts_manager", "drama3_runtime_manager", "drama3_manager"):
        candidate = getattr(app_instance, name, None)
        if candidate is not None:
            runtime = candidate
            break
    config = getattr(app_instance, "config", None)
    nested = getattr(config, "config", None)
    if nested is not None:
        config = nested
    service = Drama3VoiceService(runtime=runtime, config=config)
    try:
        setattr(app_instance, "_aoitalk_drama3_voice_service", service)
    except Exception:
        pass
    return service


__all__ = [
    "DRAMA3_SAMPLE_RATE",
    "Drama3Error",
    "Drama3RuntimeError",
    "Drama3VoiceService",
    "get_drama3_voice_service",
]
