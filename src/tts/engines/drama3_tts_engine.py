"""Client adapter for the external Drama3 TTS service(s).

The service(s) own model weights and generated-voice caches.  AoiTalk only
validates the request contract, routes each model ID to its configured loopback
endpoint (v1 or v2), sends one synthesis request and normalizes the returned
WAV/PCM to the audio bytes expected by the existing playback path.  No model
download or service rebuild is performed here.

When both v1 and v2 services are configured, switching between them probes the
peer service briefly and asks it to unload only if it has a resident model and
is completely idle (``queue_depth == 0``), avoiding GPU VRAM contention without
disrupting active work.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import io
import logging
import os
import re
import shlex
import subprocess
import wave
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Callable, Literal

import httpx

from src.runtime_paths import HOME_ROOT
from ..drama3_config import (
    DRAMA3_CHANNELS,
    DRAMA3_DEFAULT_BASE_URL,
    DRAMA3_DEFAULT_MODEL,
    DRAMA3_DEFAULT_RESPONSE_FORMAT,
    DRAMA3_DEFAULT_TEMPERATURE,
    DRAMA3_DEFAULT_TOP_K,
    DRAMA3_DEFAULT_TOP_P,
    DRAMA3_MODEL_IDS,
    DRAMA3_SAMPLE_RATE,
    DRAMA3_SAMPLE_WIDTH,
    DRAMA3_TTS_ENGINE_NAME,
    DRAMA3_V1_MODEL_IDS,
    DRAMA3_V2_DEFAULT_BASE_URL,
    DRAMA3_V2_DEFAULT_TEMPERATURE,
    DRAMA3_V2_DEFAULT_TOP_K,
    DRAMA3_V2_DEFAULT_TOP_P,
    DRAMA3_V2_MODEL_IDS,
    drama3_default_generation_settings,
    drama3_settings_from_config,
    is_drama3_v2_model,
    is_loopback_drama3_url,
    normalize_drama3_base_url,
    normalize_drama3_generation_settings,
    normalize_drama3_model,
    normalize_drama3_reference_wavs,
    normalize_drama3_response_format,
    normalize_drama3_settings,
    normalize_drama3_voice,
)


logger = logging.getLogger(__name__)
_MAX_SERVICE_ERROR_DETAIL = 400
_DEFAULT_PEER_PROBE_TIMEOUT = 0.5
_DEFAULT_PEER_UNLOAD_TIMEOUT = 15.0
_DEFAULT_STATUS_STARTUP_TIMEOUT = 6.0
_SERVICE_ERROR_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|token|password|secret|authorization)\b\s*[:=]\s*[^\s,;]+"
)
_SERVICE_ERROR_BEARER_RE = re.compile(r"(?i)\bBearer\s+[^\s,;]+")
_SERVICE_ERROR_URL_CREDENTIAL_RE = re.compile(
    r"(?i)(https?://)[^/\s:@]+:[^/@\s]+@"
)
_SERVICE_ERROR_HTML_RE = re.compile(r"<[^>]{1,200}>")


class Drama3TTSError(RuntimeError):
    """Bounded application-facing Drama3 failure."""


DRAMA3_TTS_DEFAULT_BASE_URL = DRAMA3_DEFAULT_BASE_URL
DRAMA3_TTS_DEFAULT_MODEL = DRAMA3_DEFAULT_MODEL
DRAMA3_TTS_DEFAULT_TEMPERATURE = DRAMA3_DEFAULT_TEMPERATURE
DRAMA3_TTS_DEFAULT_TOP_K = DRAMA3_DEFAULT_TOP_K
DRAMA3_TTS_DEFAULT_TOP_P = DRAMA3_DEFAULT_TOP_P
DRAMA3_TTS_MODEL_IDS = DRAMA3_MODEL_IDS
DRAMA3_TTS_SAMPLE_RATE = DRAMA3_SAMPLE_RATE


@dataclass
class _Drama3Endpoint:
    name: Literal["v1", "v2"]
    base_url: str
    expected_models: tuple[str, ...]
    launcher: Any
    auto_start: bool
    startup_timeout: float
    default_temperature: float
    default_top_p: float
    default_top_k: int
    log_filename: str
    process: Any | None = None
    log_handle: Any | None = None
    models: tuple[str, ...] = ()
    ready: bool = False


def pcm_to_wav(pcm: bytes, sample_rate: int = DRAMA3_SAMPLE_RATE) -> bytes:
    """Wrap signed 16-bit little-endian mono PCM in a WAV container."""

    if not isinstance(pcm, (bytes, bytearray)) or not pcm:
        raise Drama3TTSError("Drama3 TTS returned empty PCM audio")
    if len(pcm) % DRAMA3_SAMPLE_WIDTH:
        raise Drama3TTSError("Drama3 TTS returned truncated PCM audio")
    try:
        rate = int(sample_rate)
    except (TypeError, ValueError) as exc:
        raise Drama3TTSError("Drama3 PCM sample rate is invalid") from exc
    if rate <= 0:
        raise Drama3TTSError("Drama3 PCM sample rate is invalid")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(DRAMA3_CHANNELS)
        wav_file.setsampwidth(DRAMA3_SAMPLE_WIDTH)
        wav_file.setframerate(rate)
        wav_file.writeframes(bytes(pcm))
    return output.getvalue()


def validate_drama3_wav(data: bytes) -> bytes:
    """Validate the service's WAV contract and return the original bytes."""

    if not isinstance(data, (bytes, bytearray)) or not data:
        raise Drama3TTSError("Drama3 TTS returned empty WAV audio")
    try:
        with wave.open(io.BytesIO(data), "rb") as wav_file:
            channels = wav_file.getnchannels()
            width = wav_file.getsampwidth()
            rate = wav_file.getframerate()
            frames = wav_file.getnframes()
            if channels != DRAMA3_CHANNELS or width != DRAMA3_SAMPLE_WIDTH:
                raise Drama3TTSError(
                    "Drama3 TTS WAV must be mono 16-bit PCM"
                )
            if rate != DRAMA3_SAMPLE_RATE:
                raise Drama3TTSError(
                    f"Drama3 TTS WAV sample rate must be {DRAMA3_SAMPLE_RATE}Hz"
                )
            if frames <= 0:
                raise Drama3TTSError("Drama3 TTS returned empty WAV audio")
            expected_bytes = frames * channels * width
            actual_bytes = len(wav_file.readframes(frames))
            if actual_bytes != expected_bytes:
                raise Drama3TTSError("Drama3 TTS returned truncated WAV audio")
    except Drama3TTSError:
        raise
    except (wave.Error, EOFError, ValueError) as exc:
        raise Drama3TTSError("Drama3 TTS returned invalid WAV audio") from exc
    return bytes(data)


def _response_content(response: Any) -> bytes:
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content)
    read = getattr(response, "read", None)
    if callable(read):
        value = read()
        if isinstance(value, (bytes, bytearray)):
            return bytes(value)
    raise Drama3TTSError("Drama3 TTS response contained no audio bytes")


def _response_headers(response: Any) -> Mapping[str, Any]:
    headers = getattr(response, "headers", None)
    return headers if isinstance(headers, Mapping) else {}


def _response_error_detail(response: Any) -> str:
    """Extract a bounded, redacted detail from structured service JSON only."""

    try:
        payload = response.json()
    except Exception:
        return ""
    if not isinstance(payload, Mapping):
        return ""

    error = payload.get("error")
    candidates: list[Any] = []
    if isinstance(error, Mapping):
        candidates.extend((error.get("message"), error.get("detail")))
    # Some OpenAI-compatible wrappers put ``detail`` at the top level.  This
    # still reads a known JSON field, never the raw response body.
    candidates.extend((payload.get("message"), payload.get("detail")))
    detail_parts = [
        value.strip()
        for value in candidates
        if isinstance(value, str) and value.strip()
    ]
    detail = " | ".join(detail_parts)
    if not detail:
        return ""
    detail = re.sub(r"[\x00-\x1f\x7f]+", " ", detail)
    detail = _SERVICE_ERROR_HTML_RE.sub(" ", detail)
    detail = _SERVICE_ERROR_SECRET_RE.sub(r"\1=[REDACTED]", detail)
    detail = _SERVICE_ERROR_BEARER_RE.sub("Bearer [REDACTED]", detail)
    detail = _SERVICE_ERROR_URL_CREDENTIAL_RE.sub(r"\1[REDACTED]@", detail)
    return " ".join(detail.split())[:_MAX_SERVICE_ERROR_DETAIL].rstrip()


def _header_value(headers: Mapping[str, Any], name: str) -> Any:
    wanted = name.casefold()
    for key, value in headers.items():
        if str(key).casefold() == wanted:
            return value
    return None


def _model_ids(payload: Any) -> list[str]:
    """Extract model IDs from OpenAI-style or compact Drama3 responses."""

    candidates: Any = payload
    if isinstance(payload, Mapping):
        candidates = payload.get("data")
        if candidates is None:
            candidates = payload.get("models")
        if candidates is None:
            candidates = payload.get("model_ids")
    if isinstance(candidates, Mapping):
        candidates = [candidates]
    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
        return []
    ids: list[str] = []
    for candidate in candidates:
        if isinstance(candidate, str):
            model_id = candidate.strip()
        elif isinstance(candidate, Mapping):
            model_id = str(
                candidate.get("id")
                or candidate.get("model")
                or candidate.get("name")
                or ""
            ).strip()
        else:
            model_id = ""
        if model_id:
            ids.append(model_id)
    return ids


def _known_model_ids(
    ids: Sequence[str],
    *,
    expected_ids: Sequence[str] = DRAMA3_V1_MODEL_IDS,
) -> tuple[str, ...]:
    """Keep known IDs for one service slot and require its complete catalog."""

    expected = tuple(expected_ids)
    known = tuple(dict.fromkeys(model_id for model_id in ids if model_id in expected))
    if not expected or not set(expected).issubset(known):
        return ()
    return known


def _is_connection_failure(exc: BaseException | None) -> bool:
    """Return True when an exception indicates connection refusal or drop."""

    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(
            current,
            (
                ConnectionError,
                httpx.NetworkError,
                httpx.RemoteProtocolError,
                httpx.ConnectTimeout,
            ),
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


def _is_peer_loaded_and_idle(health_payload: Any) -> bool:
    """Return True only when the peer service reports a loaded, idle worker.

    ``service.py`` exposes ``ready``, ``model`` and ``queue_depth`` on
    ``GET /health``.  When ``queue_depth`` is missing or non-zero, fail safe
    and leave the peer untouched so active or queued synthesis is never
    interrupted.
    """

    if not isinstance(health_payload, Mapping):
        return False
    model = health_payload.get("model")
    has_loaded_model = (health_payload.get("ready") is True) or (
        isinstance(model, str) and bool(model.strip())
    )
    if not has_loaded_model:
        return False
    queue_depth = health_payload.get("queue_depth")
    if isinstance(queue_depth, bool) or not isinstance(queue_depth, int):
        return False
    return queue_depth == 0


def build_drama3_payload(
    model: Any,
    text: str,
    *,
    voice: Any = "none",
    reference_wavs: Any = None,
    seed: Any = None,
    temperature: Any = None,
    top_k: Any = None,
    top_p: Any = None,
    response_format: Any = DRAMA3_DEFAULT_RESPONSE_FORMAT,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build and validate the exact Drama3 ``/v1/audio/speech`` payload.

    The text is intentionally not stripped or rewritten.  Emotion/control
    tags emitted by the LLM are part of ``input`` and must reach Drama3 as-is.
    """

    if not isinstance(text, str) or not text.strip():
        raise ValueError("Drama3 input text is required")
    normalized_model = normalize_drama3_model(model)
    normalized_voice = normalize_drama3_voice(voice, base_dir=base_dir)
    normalized_reference_wavs = normalize_drama3_reference_wavs(
        reference_wavs,
        base_dir=base_dir,
    )
    if normalized_voice != "none" and normalized_reference_wavs:
        raise ValueError(
            "Drama3 voice path cannot be combined with reference_wavs"
        )
    defaults = drama3_default_generation_settings(normalized_model)
    payload: dict[str, Any] = {
        "model": normalized_model,
        "input": text,
        "voice": normalized_voice,
        "reference_wavs": normalized_reference_wavs,
        "response_format": normalize_drama3_response_format(response_format),
    }
    generation = normalize_drama3_generation_settings(
        {
            "seed": seed,
            "temperature": defaults["temperature"] if temperature is None else temperature,
            "top_k": defaults["top_k"] if top_k is None else top_k,
            "top_p": defaults["top_p"] if top_p is None else top_p,
        }
    )
    payload.update(generation)
    return payload


class Drama3TTSEngine:
    """Async local HTTP adapter returning AoiTalk-compatible WAV bytes."""

    DEFAULT_BASE_URL = DRAMA3_DEFAULT_BASE_URL
    DEFAULT_V2_BASE_URL = DRAMA3_V2_DEFAULT_BASE_URL
    DEFAULT_MODEL = DRAMA3_DEFAULT_MODEL
    MODEL_IDS = DRAMA3_MODEL_IDS
    V1_MODEL_IDS = DRAMA3_V1_MODEL_IDS
    V2_MODEL_IDS = DRAMA3_V2_MODEL_IDS
    DEFAULT_SAMPLE_RATE = DRAMA3_SAMPLE_RATE
    DEFAULT_STATUS_STARTUP_TIMEOUT = _DEFAULT_STATUS_STARTUP_TIMEOUT

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        voice: str | None = None,
        reference_wavs: Sequence[Mapping[str, Any]] | None = None,
        seed: int | None = None,
        temperature: float | None = None,
        top_k: int | None = None,
        top_p: float | None = None,
        response_format: str | None = None,
        launcher: str | Sequence[str] | None = None,
        auto_start: bool | None = None,
        startup_timeout: float | None = None,
        timeout: float | None = None,
        v2_base_url: str | None = None,
        v2_launcher: str | Sequence[str] | None = None,
        v2_auto_start: bool | None = None,
        v2_startup_timeout: float | None = None,
        v2_temperature: float | None = None,
        v2_top_k: int | None = None,
        v2_top_p: float | None = None,
        peer_probe_timeout: float = _DEFAULT_PEER_PROBE_TIMEOUT,
        peer_unload_timeout: float = _DEFAULT_PEER_UNLOAD_TIMEOUT,
        status_startup_timeout: float = _DEFAULT_STATUS_STARTUP_TIMEOUT,
        config: Any | None = None,
        http_client: Any | None = None,
        process_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.repo_root = HOME_ROOT
        settings = drama3_settings_from_config(config)
        normalize_drama3_settings(settings)
        if base_url is not None:
            settings["base_url"] = base_url
        if model is not None:
            settings["model"] = model
        if voice is not None:
            settings["voice"] = voice
        if reference_wavs is not None:
            settings["reference_wavs"] = list(reference_wavs)
        for key, value in {
            "seed": seed,
            "temperature": temperature,
            "top_k": top_k,
            "top_p": top_p,
            "response_format": response_format,
            "launcher": launcher,
            "startup_timeout": startup_timeout,
            "timeout": timeout,
        }.items():
            if value is not None:
                settings[key] = value
        if auto_start is not None:
            settings["auto_start"] = auto_start

        v2_settings = dict(settings.get("v2") or {})
        for key, value in {
            "base_url": v2_base_url,
            "launcher": v2_launcher,
            "startup_timeout": v2_startup_timeout,
            "temperature": v2_temperature,
            "top_k": v2_top_k,
            "top_p": v2_top_p,
        }.items():
            if value is not None:
                v2_settings[key] = value
        if v2_auto_start is not None:
            v2_settings["auto_start"] = v2_auto_start

        self.default_model = normalize_drama3_model(settings.get("model"))
        self.default_voice = normalize_drama3_voice(settings.get("voice"))
        self.default_reference_wavs = settings.get("reference_wavs")
        self.default_seed = settings.get("seed")
        self.default_temperature = float(
            settings.get("temperature", DRAMA3_DEFAULT_TEMPERATURE)
        )
        self.default_top_k = int(settings.get("top_k", DRAMA3_DEFAULT_TOP_K))
        self.default_top_p = float(settings.get("top_p", DRAMA3_DEFAULT_TOP_P))
        self.default_response_format = normalize_drama3_response_format(
            settings.get("response_format")
        )
        self.timeout = float(settings.get("timeout", 900.0))
        self.peer_probe_timeout = max(0.05, float(peer_probe_timeout))
        self.peer_unload_timeout = max(0.1, float(peer_unload_timeout))
        self.status_startup_timeout = max(0.05, float(status_startup_timeout))

        v1_launcher = launcher if launcher is not None else settings.get("launcher")
        v1_auto_start = bool(settings.get("auto_start", bool(v1_launcher)))
        v1_startup_timeout = float(settings.get("startup_timeout", 30.0))

        resolved_v2_launcher = (
            v2_launcher if v2_launcher is not None else v2_settings.get("launcher")
        )
        resolved_v2_auto_start = bool(
            v2_settings.get("auto_start", v1_auto_start if resolved_v2_launcher else False)
        )
        resolved_v2_startup_timeout = float(
            v2_settings.get("startup_timeout", v1_startup_timeout)
        )
        resolved_v2_generation = normalize_drama3_generation_settings(
            {
                "temperature": v2_settings.get(
                    "temperature", DRAMA3_V2_DEFAULT_TEMPERATURE
                ),
                "top_k": v2_settings.get("top_k", DRAMA3_V2_DEFAULT_TOP_K),
                "top_p": v2_settings.get("top_p", DRAMA3_V2_DEFAULT_TOP_P),
            }
        )

        self._v1 = _Drama3Endpoint(
            name="v1",
            base_url=normalize_drama3_base_url(settings.get("base_url")),
            expected_models=DRAMA3_V1_MODEL_IDS,
            launcher=v1_launcher,
            auto_start=v1_auto_start,
            startup_timeout=v1_startup_timeout,
            default_temperature=self.default_temperature,
            default_top_p=self.default_top_p,
            default_top_k=self.default_top_k,
            log_filename="drama3-service.log",
        )
        self._v2 = _Drama3Endpoint(
            name="v2",
            base_url=normalize_drama3_base_url(
                v2_settings.get("base_url"),
                default=DRAMA3_V2_DEFAULT_BASE_URL,
            ),
            expected_models=DRAMA3_V2_MODEL_IDS,
            launcher=resolved_v2_launcher,
            auto_start=resolved_v2_auto_start,
            startup_timeout=resolved_v2_startup_timeout,
            default_temperature=float(
                resolved_v2_generation.get(
                    "temperature", DRAMA3_V2_DEFAULT_TEMPERATURE
                )
            ),
            default_top_p=float(
                resolved_v2_generation.get("top_p", DRAMA3_V2_DEFAULT_TOP_P)
            ),
            default_top_k=int(
                resolved_v2_generation.get("top_k", DRAMA3_V2_DEFAULT_TOP_K)
            ),
            log_filename="drama3-v2-service.log",
        )
        self._endpoints: tuple[_Drama3Endpoint, _Drama3Endpoint] = (
            self._v1,
            self._v2,
        )

        # v2-facing public attributes
        self.v2_default_temperature = self._v2.default_temperature
        self.v2_default_top_p = self._v2.default_top_p
        self.v2_default_top_k = self._v2.default_top_k

        self.config = config
        self.client = http_client
        self._owns_client = http_client is None
        self._process_factory = process_factory or subprocess.Popen
        self._models: tuple[str, ...] = ()
        self._initialized = False
        self._active_tasks: set[asyncio.Task[Any]] = set()

    @property
    def base_url(self) -> str:
        return self._v1.base_url

    @base_url.setter
    def base_url(self, value: str) -> None:
        self._v1.base_url = value

    @property
    def v2_base_url(self) -> str:
        return self._v2.base_url

    @v2_base_url.setter
    def v2_base_url(self, value: str) -> None:
        self._v2.base_url = value

    @property
    def launcher(self) -> Any:
        return self._v1.launcher

    @launcher.setter
    def launcher(self, value: Any) -> None:
        self._v1.launcher = value

    @property
    def auto_start(self) -> bool:
        return self._v1.auto_start

    @auto_start.setter
    def auto_start(self, value: bool) -> None:
        self._v1.auto_start = bool(value)

    @property
    def startup_timeout(self) -> float:
        return self._v1.startup_timeout

    @startup_timeout.setter
    def startup_timeout(self, value: float) -> None:
        self._v1.startup_timeout = float(value)

    @property
    def v2_launcher(self) -> Any:
        return self._v2.launcher

    @v2_launcher.setter
    def v2_launcher(self, value: Any) -> None:
        self._v2.launcher = value

    @property
    def v2_auto_start(self) -> bool:
        return self._v2.auto_start

    @v2_auto_start.setter
    def v2_auto_start(self, value: bool) -> None:
        self._v2.auto_start = bool(value)

    @property
    def v2_startup_timeout(self) -> float:
        return self._v2.startup_timeout

    @v2_startup_timeout.setter
    def v2_startup_timeout(self, value: float) -> None:
        self._v2.startup_timeout = float(value)

    @property
    def process(self) -> Any | None:
        return self._v1.process

    @process.setter
    def process(self, value: Any | None) -> None:
        self._v1.process = value

    @property
    def _log_handle(self) -> Any | None:
        return self._v1.log_handle

    @_log_handle.setter
    def _log_handle(self, value: Any | None) -> None:
        self._v1.log_handle = value

    @property
    def models(self) -> tuple[str, ...]:
        return self._models

    @property
    def initialized(self) -> bool:
        return self._initialized

    def _endpoint_for_model(self, model_id: str) -> _Drama3Endpoint:
        return self._v2 if is_drama3_v2_model(model_id) else self._v1

    def _peer_endpoint(self, endpoint: _Drama3Endpoint) -> _Drama3Endpoint:
        return self._v1 if endpoint is self._v2 else self._v2

    def _refresh_known_models(self) -> tuple[str, ...]:
        combined: list[str] = []
        for endpoint in self._endpoints:
            for model_id in endpoint.models:
                if model_id not in combined:
                    combined.append(model_id)
        self._models = tuple(combined)
        return self._models

    def _ensure_http_client(self) -> None:
        if self.client is None:
            self.client = httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                # The runtime is a local/shared service.  Do not let
                # HTTP(S)_PROXY environment variables route audio or
                # transcripts outside the configured service boundary.
                trust_env=False,
                headers={"accept": "audio/wav, audio/pcm"},
            )
            self._owns_client = True

    def _can_auto_start(self, endpoint: _Drama3Endpoint) -> bool:
        return bool(endpoint.launcher) and bool(endpoint.auto_start)

    def _effective_startup_deadline(
        self,
        endpoint: _Drama3Endpoint,
        *,
        overall_deadline: float | None = None,
    ) -> float:
        now = asyncio.get_running_loop().time()
        ep_deadline = now + max(0.01, endpoint.startup_timeout)
        if overall_deadline is None:
            return ep_deadline
        return min(ep_deadline, overall_deadline)

    async def initialize(
        self,
        *,
        target_model: str | None = None,
        startup_timeout: float | None = None,
    ) -> bool:
        """Verify available service(s), optionally starting the needed launcher."""

        if self._initialized:
            return True
        try:
            # Validate again here because explicit constructor overrides are
            # applied after the shared settings normalizer.
            self._v1.base_url = normalize_drama3_base_url(self._v1.base_url)
            self._v2.base_url = normalize_drama3_base_url(
                self._v2.base_url,
                default=DRAMA3_V2_DEFAULT_BASE_URL,
            )
            self._ensure_http_client()
            loop = asyncio.get_running_loop()
            overall_deadline = (
                loop.time() + max(0.0, float(startup_timeout))
                if startup_timeout is not None
                else None
            )

            if target_model is not None:
                target = self._endpoint_for_model(normalize_drama3_model(target_model))
                deadline = self._effective_startup_deadline(
                    target,
                    overall_deadline=overall_deadline,
                )
                remaining = deadline - loop.time()
                initial_timeout = max(
                    0.01,
                    min(2.0, remaining if remaining > 0 else 0.5),
                )
                if await self._probe_endpoint_with_timeout(target, initial_timeout):
                    self._initialized = True
                    return True
                if self._can_auto_start(target) and deadline > loop.time():
                    self._launch_endpoint(target)
                    if await self._wait_for_endpoint(target, deadline=deadline):
                        self._initialized = True
                        return True
                logger.warning(
                    "Drama3 TTS (%s) service is not ready at %s",
                    target.name,
                    target.base_url,
                )
                return False

            # Probe both endpoints concurrently with a short timeout so a
            # stopped v1 or v2 does not block the other from working.
            v1_remaining = (
                self._effective_startup_deadline(
                    self._v1,
                    overall_deadline=overall_deadline,
                )
                - loop.time()
            )
            v2_remaining = (
                self._effective_startup_deadline(
                    self._v2,
                    overall_deadline=overall_deadline,
                )
                - loop.time()
            )
            probe_results = await asyncio.gather(
                self._probe_endpoint_with_timeout(
                    self._v1,
                    max(0.01, min(2.0, v1_remaining if v1_remaining > 0 else 0.5)),
                ),
                self._probe_endpoint_with_timeout(
                    self._v2,
                    max(0.01, min(2.0, v2_remaining if v2_remaining > 0 else 0.5)),
                ),
            )
            if any(probe_results):
                self._initialized = True
                return True

            launchable = [ep for ep in self._endpoints if self._can_auto_start(ep)]
            if len(launchable) == 1:
                endpoint = launchable[0]
                deadline = self._effective_startup_deadline(
                    endpoint,
                    overall_deadline=overall_deadline,
                )
                if deadline > loop.time():
                    self._launch_endpoint(endpoint)
                    if await self._wait_for_endpoint(endpoint, deadline=deadline):
                        self._initialized = True
                        return True
            elif len(launchable) > 1:
                # Start the configured default model's endpoint so status checks
                # and default synthesis find a running service.  Even if the
                # default endpoint fails to start, keep the engine initialized
                # because the peer endpoint can still auto-start on demand.
                default_endpoint = self._endpoint_for_model(self.default_model)
                deadline = self._effective_startup_deadline(
                    default_endpoint,
                    overall_deadline=overall_deadline,
                )
                if deadline > loop.time():
                    try:
                        self._launch_endpoint(default_endpoint)
                    except Exception as exc:
                        logger.warning(
                            "Drama3 TTS (%s) auto-start failed during initialize (%s)",
                            default_endpoint.name,
                            type(exc).__name__,
                        )
                    else:
                        if not await self._wait_for_endpoint(
                            default_endpoint,
                            deadline=deadline,
                        ):
                            logger.warning(
                                "Drama3 TTS (%s) service is not ready at %s; peer remains available",
                                default_endpoint.name,
                                default_endpoint.base_url,
                            )
                self._initialized = True
                return True

            logger.warning(
                "Drama3 TTS service is not ready at %s or %s",
                self._v1.base_url,
                self._v2.base_url,
            )
            return False
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Drama3 TTS initialization failed (%s)", type(exc).__name__)
            return False

    async def _request_url(
        self,
        base_url: str,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Any:
        if self.client is None:
            raise Drama3TTSError("Drama3 TTS HTTP client is not initialized")
        request = getattr(self.client, method, None)
        if not callable(request):
            raise Drama3TTSError("Drama3 TTS HTTP client does not support the request")
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        try:
            return await request(f"{base_url}{path}", **kwargs)
        except asyncio.CancelledError:
            # httpx and aiohttp both propagate cancellation to their socket;
            # re-raise so voice-session interruption cannot deliver stale audio.
            raise
        except Exception as exc:
            raise Drama3TTSError(
                f"Drama3 TTS {method.upper()} request failed"
            ) from exc
        finally:
            if task is not None:
                self._active_tasks.discard(task)

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        return await self._request_url(self._v1.base_url, method, path, **kwargs)

    async def _request_endpoint(
        self,
        endpoint: _Drama3Endpoint,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Any:
        return await self._request_url(endpoint.base_url, method, path, **kwargs)

    async def _probe_service(self) -> bool:
        return await self._probe_service_with_timeout()

    async def _probe_service_with_timeout(self, timeout: float = 2.0) -> bool:
        results = await asyncio.gather(
            self._probe_endpoint_with_timeout(self._v1, timeout),
            self._probe_endpoint_with_timeout(self._v2, timeout),
        )
        return any(results)

    async def _probe_endpoint_with_timeout(
        self,
        endpoint: _Drama3Endpoint,
        timeout: float = 2.0,
    ) -> bool:
        deadline = asyncio.get_running_loop().time() + max(0.01, float(timeout))
        try:
            health_timeout = max(
                0.01,
                min(2.0, deadline - asyncio.get_running_loop().time()),
            )
            health = await asyncio.wait_for(
                self._request_endpoint(endpoint, "get", "/health"),
                timeout=health_timeout,
            )
            if int(getattr(health, "status_code", 0) or 0) != 200:
                endpoint.ready = False
                endpoint.models = ()
                self._refresh_known_models()
                return False
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                endpoint.ready = False
                return False
            models_timeout = min(2.0, remaining)
            models = await asyncio.wait_for(
                self._request_endpoint(endpoint, "get", "/v1/models"),
                timeout=models_timeout,
            )
            if int(getattr(models, "status_code", 0) or 0) != 200:
                endpoint.ready = False
                endpoint.models = ()
                self._refresh_known_models()
                return False
            payload = models.json()
            ids = tuple(dict.fromkeys(_model_ids(payload)))
            if not ids:
                endpoint.ready = False
                endpoint.models = ()
                self._refresh_known_models()
                return False
            unsupported = [
                model_id for model_id in ids if model_id not in self.MODEL_IDS
            ]
            if unsupported:
                logger.warning("Drama3 service advertised unknown model ids")
            known_ids = _known_model_ids(ids, expected_ids=endpoint.expected_models)
            if not known_ids:
                endpoint.ready = False
                endpoint.models = ()
                self._refresh_known_models()
                return False
            endpoint.models = known_ids
            endpoint.ready = True
            self._refresh_known_models()
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            endpoint.ready = False
            endpoint.models = ()
            self._refresh_known_models()
            return False

    async def _ensure_endpoint_ready(self, endpoint: _Drama3Endpoint) -> None:
        if endpoint.ready:
            return
        deadline = asyncio.get_running_loop().time() + endpoint.startup_timeout
        initial_timeout = max(
            0.01,
            min(2.0, deadline - asyncio.get_running_loop().time()),
        )
        if await self._probe_endpoint_with_timeout(endpoint, initial_timeout):
            return
        if self._can_auto_start(endpoint):
            self._launch_endpoint(endpoint)
            if await self._wait_for_endpoint(endpoint, deadline=deadline):
                return
        raise Drama3TTSError(
            f"Drama3 TTS ({endpoint.name}) service is not ready at {endpoint.base_url}"
        )

    async def _release_idle_peer_before_synthesis(
        self,
        target: _Drama3Endpoint,
    ) -> None:
        """Unload an idle peer service before synthesis to avoid GPU contention.

        Checks the peer with a short timeout so a stopped peer never delays
        synthesis.  If the peer is busy (``queue_depth > 0``) or unreachable,
        synthesis continues without touching the peer.
        """

        peer = self._peer_endpoint(target)
        if peer.base_url == target.base_url:
            return
        try:
            response = await asyncio.wait_for(
                self._request_endpoint(peer, "get", "/health"),
                timeout=self.peer_probe_timeout,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        status = int(getattr(response, "status_code", 0) or 0)
        if status != 200:
            return
        try:
            health_payload = response.json()
        except Exception:
            return
        if not _is_peer_loaded_and_idle(health_payload):
            return
        try:
            await asyncio.wait_for(
                self._request_endpoint(peer, "post", "/v1/drama3/unload", json={}),
                timeout=self.peer_unload_timeout,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(
                "Drama3 peer unload skipped for %s (%s)",
                peer.name,
                type(exc).__name__,
            )

    def _distinct_endpoints(self) -> list[_Drama3Endpoint]:
        endpoints: list[_Drama3Endpoint] = [self._v1]
        if self._v2.base_url != self._v1.base_url:
            endpoints.append(self._v2)
        return endpoints

    async def _endpoint_health(
        self,
        endpoint: _Drama3Endpoint,
        *,
        timeout: float | None = None,
    ) -> tuple[bool, dict[str, Any] | None, str | None]:
        request_timeout = (
            min(2.0, self.timeout)
            if timeout is None
            else max(0.05, min(2.0, self.timeout, float(timeout)))
        )
        try:
            response = await asyncio.wait_for(
                self._request_endpoint(endpoint, "get", "/health"),
                timeout=request_timeout,
            )
            status = int(getattr(response, "status_code", 0) or 0)
            if status >= 400:
                return False, None, f"HTTP {status}"
            try:
                payload = response.json()
            except Exception:
                payload = {"status": "ok"}
            if not isinstance(payload, Mapping):
                payload = {"status": "ok"}
            return True, dict(payload), None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return False, None, str(exc) or type(exc).__name__

    def _default_health_launch_target(self) -> _Drama3Endpoint | None:
        default_endpoint = self._endpoint_for_model(self.default_model)
        if self._can_auto_start(default_endpoint):
            return default_endpoint
        peer = self._peer_endpoint(default_endpoint)
        if self._can_auto_start(peer):
            return peer
        return None

    async def _start_endpoint_for_health(
        self,
        endpoint: _Drama3Endpoint,
        *,
        deadline: float,
    ) -> tuple[bool, dict[str, Any] | None, str | None]:
        ep_deadline = self._effective_startup_deadline(
            endpoint,
            overall_deadline=deadline,
        )
        if ep_deadline <= asyncio.get_running_loop().time():
            return False, None, "startup timeout"
        try:
            self._launch_endpoint(endpoint)
        except Exception as exc:
            logger.warning(
                "Drama3 TTS (%s) auto-start failed during health check (%s)",
                endpoint.name,
                type(exc).__name__,
            )
            return False, None, str(exc) or type(exc).__name__
        if await self._wait_for_endpoint(endpoint, deadline=ep_deadline):
            return await self._endpoint_health(endpoint)
        return False, None, "startup timeout"

    async def health(self, *, startup_timeout: float | None = None) -> Any:
        """Return healthy if either v1 or v2 is reachable; fail if both are down."""

        self._ensure_http_client()
        loop = asyncio.get_running_loop()
        budget = (
            self.status_startup_timeout
            if startup_timeout is None
            else max(0.0, float(startup_timeout))
        )
        deadline = loop.time() + budget
        probe_timeout = (
            max(0.05, min(2.0, self.timeout, budget * 0.5))
            if budget > 0
            else min(0.5, self.timeout)
        )

        results = await asyncio.gather(
            self._endpoint_health(self._v1, timeout=probe_timeout),
            self._endpoint_health(self._v2, timeout=probe_timeout),
        )
        v1_ok, v1_payload, v1_err = results[0]
        v2_ok, v2_payload, v2_err = results[1]

        if not v1_ok and not v2_ok and deadline > loop.time():
            target = self._default_health_launch_target()
            if target is not None:
                started = await self._start_endpoint_for_health(
                    target,
                    deadline=deadline,
                )
                if target is self._v1:
                    v1_ok, v1_payload, v1_err = started
                else:
                    v2_ok, v2_payload, v2_err = started

        if not v1_ok and not v2_ok:
            detail = v1_err or v2_err or "service unavailable"
            raise Drama3TTSError(f"Drama3 TTS health check failed ({detail})")

        primary = v1_payload if v1_ok and v1_payload is not None else v2_payload
        merged: dict[str, Any] = dict(primary or {})
        merged["ok"] = True
        merged["status"] = "ok"
        active_payloads = [p for ok, p in ((v1_ok, v1_payload), (v2_ok, v2_payload)) if ok and p]
        if any(p.get("ready") is True for p in active_payloads):
            ready_payload = next(p for p in active_payloads if p.get("ready") is True)
            merged["ready"] = True
            if "model" in ready_payload:
                merged["model"] = ready_payload.get("model")
        merged["endpoints"] = {
            "v1": v1_payload if v1_ok else {"ok": False, "status": "unavailable"},
            "v2": v2_payload if v2_ok else {"ok": False, "status": "unavailable"},
        }
        return merged

    async def _endpoint_models(
        self,
        endpoint: _Drama3Endpoint,
        *,
        timeout: float | None = None,
    ) -> tuple[str, ...]:
        request_timeout = (
            min(2.0, self.timeout)
            if timeout is None
            else max(0.05, min(2.0, self.timeout, float(timeout)))
        )
        try:
            response = await asyncio.wait_for(
                self._request_endpoint(endpoint, "get", "/v1/models"),
                timeout=request_timeout,
            )
            status = int(getattr(response, "status_code", 0) or 0)
            if status >= 400:
                endpoint.models = ()
                endpoint.ready = False
                return ()
            ids = _known_model_ids(
                _model_ids(response.json()),
                expected_ids=endpoint.expected_models,
            )
            endpoint.models = ids
            if ids:
                endpoint.ready = True
            return ids
        except asyncio.CancelledError:
            raise
        except Exception:
            endpoint.models = ()
            endpoint.ready = False
            return ()

    async def _start_endpoint_for_models(
        self,
        endpoint: _Drama3Endpoint,
        *,
        deadline: float,
    ) -> tuple[str, ...]:
        ep_deadline = self._effective_startup_deadline(
            endpoint,
            overall_deadline=deadline,
        )
        if ep_deadline <= asyncio.get_running_loop().time():
            return ()
        try:
            self._launch_endpoint(endpoint)
        except Exception as exc:
            logger.warning(
                "Drama3 TTS (%s) auto-start failed during model listing (%s)",
                endpoint.name,
                type(exc).__name__,
            )
            return ()
        if await self._wait_for_endpoint(endpoint, deadline=ep_deadline):
            return endpoint.models
        return ()

    async def list_models(self, *, startup_timeout: float | None = None) -> list[str]:
        """Fetch and combine advertised model IDs from all reachable endpoints."""

        self._ensure_http_client()
        loop = asyncio.get_running_loop()
        budget = (
            self.status_startup_timeout
            if startup_timeout is None
            else max(0.0, float(startup_timeout))
        )
        deadline = loop.time() + budget
        probe_timeout = (
            max(0.05, min(2.0, self.timeout, budget * 0.5))
            if budget > 0
            else min(0.5, self.timeout)
        )

        v1_ids, v2_ids = await asyncio.gather(
            self._endpoint_models(self._v1, timeout=probe_timeout),
            self._endpoint_models(self._v2, timeout=probe_timeout),
        )

        if deadline > loop.time():
            to_start = [
                ep
                for ep, ids in ((self._v1, v1_ids), (self._v2, v2_ids))
                if not ids and self._can_auto_start(ep)
            ]
            if to_start:
                started_results = await asyncio.gather(
                    *(
                        self._start_endpoint_for_models(ep, deadline=deadline)
                        for ep in to_start
                    )
                )
                for ep, ids in zip(to_start, started_results):
                    if ids:
                        if ep is self._v1:
                            v1_ids = ids
                        else:
                            v2_ids = ids

        combined = tuple(dict.fromkeys((*v1_ids, *v2_ids)))
        if not combined:
            self._models = ()
            raise Drama3TTSError("Drama3 TTS model listing is empty")
        self._models = combined
        return list(combined)

    async def _wait_for_endpoint(
        self,
        endpoint: _Drama3Endpoint,
        *,
        deadline: float | None = None,
    ) -> bool:
        if deadline is None:
            deadline = asyncio.get_running_loop().time() + endpoint.startup_timeout
        while asyncio.get_running_loop().time() < deadline:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            if await self._probe_endpoint_with_timeout(endpoint, remaining):
                return True
            sleep_for = min(0.25, deadline - asyncio.get_running_loop().time())
            if sleep_for <= 0:
                break
            await asyncio.sleep(sleep_for)
        return False

    def _launcher_command_for(self, launcher: Any) -> list[str]:
        if isinstance(launcher, Sequence) and not isinstance(launcher, (str, bytes)):
            command = [str(item) for item in launcher if str(item)]
        else:
            text = str(launcher or "").strip()
            if not text:
                raise Drama3TTSError("Drama3 launcher is not configured")
            command_parts = shlex.split(text, posix=(os.name != "nt"))
            path_text = (
                command_parts[0].strip('"')
                if len(command_parts) == 1
                else text
            )
            path = Path(os.path.expandvars(path_text)).expanduser()
            if path.suffix.casefold() == ".ps1" and (
                path.is_file() or len(command_parts) == 1
            ):
                command = [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(path),
                ]
            else:
                command = shlex.split(text, posix=(os.name != "nt"))
        if not command:
            raise Drama3TTSError("Drama3 launcher is not configured")
        return command

    def _launch_endpoint(self, endpoint: _Drama3Endpoint) -> None:
        if (
            endpoint.process is not None
            and getattr(endpoint.process, "poll", lambda: None)() is None
        ):
            return
        command = self._launcher_command_for(endpoint.launcher)
        if not is_loopback_drama3_url(endpoint.base_url):
            raise Drama3TTSError(
                "Drama3 launcher requires a loopback service URL"
            )
        temp_root = HOME_ROOT / "temp" / "drama3-runtime"
        temp_root.mkdir(parents=True, exist_ok=True)
        child_env = os.environ.copy()
        child_env.update(
            {
                "TEMP": str(temp_root),
                "TMP": str(temp_root),
                "TMPDIR": str(temp_root),
            }
        )
        if endpoint.name == "v2":
            child_env["AOITALK_DRAMA3_V2_BASE_URL"] = endpoint.base_url
        else:
            child_env["AOITALK_DRAMA3_BASE_URL"] = endpoint.base_url

        endpoint.log_handle = open(
            temp_root / endpoint.log_filename,
            "a",
            encoding="utf-8",
            errors="replace",
        )
        kwargs: dict[str, Any] = {
            "env": child_env,
            "cwd": str(temp_root),
            "stdin": subprocess.DEVNULL,
            "stdout": endpoint.log_handle,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            startupinfo_type = getattr(subprocess, "STARTUPINFO", None)
            if startupinfo_type is not None:
                startupinfo = startupinfo_type()
                startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
                startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
                kwargs["startupinfo"] = startupinfo
        try:
            endpoint.process = self._process_factory(command, **kwargs)
        except Exception:
            log_handle, endpoint.log_handle = endpoint.log_handle, None
            if log_handle is not None:
                log_handle.close()
            raise

    def _build_payload(self, text: str, params: Mapping[str, Any]) -> dict[str, Any]:
        emotion = params.get("emotion", params.get("drama3_emotion"))
        input_text = text
        if isinstance(emotion, str) and emotion.strip():
            # Drama3 emotion is an inline tag supplied by the character
            # contract.  Prefix only the configured tag; never strip or
            # rewrite tags already present in the original LLM text.
            input_text = f"{emotion.strip()}{text}"
        selected_model = normalize_drama3_model(
            params.get("model") or self.default_model
        )
        endpoint = self._endpoint_for_model(selected_model)
        temperature = (
            params["temperature"]
            if params.get("temperature") is not None
            else endpoint.default_temperature
        )
        top_k = (
            params["top_k"]
            if params.get("top_k") is not None
            else endpoint.default_top_k
        )
        top_p = (
            params["top_p"]
            if params.get("top_p") is not None
            else endpoint.default_top_p
        )
        return build_drama3_payload(
            selected_model,
            input_text,
            voice=(
                params.get("voice")
                or params.get("voice_path")
                or params.get("voice_id")
                or self.default_voice
            ),
            reference_wavs=(
                params.get("reference_wavs")
                if params.get("reference_wavs") is not None
                else params.get("drama3_reference_wavs")
                if params.get("drama3_reference_wavs") is not None
                else params.get("ref_wavs")
                if params.get("ref_wavs") is not None
                else self.default_reference_wavs
            ),
            seed=params.get("seed", self.default_seed),
            temperature=temperature,
            top_k=top_k,
            top_p=top_p,
            response_format=params.get("response_format", self.default_response_format),
            base_dir=self.repo_root,
        )

    async def synthesize(self, text: str, **kwargs: Any) -> bytes | None:
        """Generate one utterance and always return a validated WAV."""

        if not isinstance(text, str) or not text.strip():
            return None
        if not self._initialized:
            raise Drama3TTSError("Drama3 TTS engine is not initialized")
        payload = self._build_payload(text, kwargs)
        target = self._endpoint_for_model(payload["model"])
        try:
            await self._ensure_endpoint_ready(target)
            await self._release_idle_peer_before_synthesis(target)
            try:
                response = await self._request_endpoint(
                    target,
                    "post",
                    "/v1/audio/speech",
                    json=payload,
                )
            except Drama3TTSError as exc:
                if _is_connection_failure(exc.__cause__):
                    target.ready = False
                    target.models = ()
                    self._refresh_known_models()
                raise
            status = int(getattr(response, "status_code", 0) or 0)
            if not 200 <= status < 300:
                detail = _response_error_detail(response)
                suffix = f": {detail}" if detail else ""
                raise Drama3TTSError(
                    f"Drama3 TTS synthesis failed (HTTP {status}){suffix}"
                )
            data = _response_content(response)
            if payload["response_format"] == "pcm":
                if data[:4] == b"RIFF":
                    raise Drama3TTSError("Drama3 PCM response contained a WAV container")
                raw_rate = _header_value(_response_headers(response), "X-Sample-Rate")
                if raw_rate is None:
                    raise Drama3TTSError("Drama3 PCM response is missing X-Sample-Rate")
                try:
                    sample_rate = int(str(raw_rate))
                except (TypeError, ValueError) as exc:
                    raise Drama3TTSError("Drama3 PCM X-Sample-Rate is invalid") from exc
                if sample_rate <= 0:
                    raise Drama3TTSError("Drama3 PCM X-Sample-Rate is invalid")
                return pcm_to_wav(data, sample_rate)
            return validate_drama3_wav(data)
        except asyncio.CancelledError:
            raise
        except Drama3TTSError:
            raise
        except Exception as exc:
            raise Drama3TTSError("Drama3 TTS synthesis failed") from exc

    def cancel(self) -> None:
        """Cancel in-flight request tasks without unloading the service."""

        current = asyncio.current_task()
        for task in tuple(self._active_tasks):
            if task is not current and not task.done():
                task.cancel()

    cancel_current = cancel

    async def _unload_endpoint(self, endpoint: _Drama3Endpoint) -> bool:
        try:
            response = await asyncio.wait_for(
                self._request_endpoint(endpoint, "post", "/v1/drama3/unload", json={}),
                timeout=min(self.peer_unload_timeout, self.timeout),
            )
            status = int(getattr(response, "status_code", 0) or 0)
            return 200 <= status < 300
        except asyncio.CancelledError:
            raise
        except Exception:
            return False

    async def unload(self) -> bool:
        """Explicitly ask both v1 and v2 services to unload their models.

        This is intentionally never called by ``cleanup`` or cancellation.
        """

        if self.client is None:
            return False
        results = await asyncio.gather(
            *(self._unload_endpoint(ep) for ep in self._distinct_endpoints())
        )
        return any(results)

    async def cleanup(self) -> None:
        """Close the client only; the shared service lifecycle is external."""

        self.cancel()
        client, self.client = self.client, None
        self._initialized = False
        for endpoint in self._endpoints:
            endpoint.ready = False
            log_handle, endpoint.log_handle = endpoint.log_handle, None
            if log_handle is not None:
                log_handle.close()
        if client is not None and self._owns_client:
            close = getattr(client, "aclose", None)
            if callable(close):
                await close()

    async def close(self) -> None:
        await self.cleanup()

    def get_voices(self) -> list[str]:
        return ["none"]


__all__ = [
    "DRAMA3_TTS_DEFAULT_BASE_URL",
    "DRAMA3_TTS_DEFAULT_MODEL",
    "DRAMA3_TTS_DEFAULT_TEMPERATURE",
    "DRAMA3_TTS_DEFAULT_TOP_K",
    "DRAMA3_TTS_DEFAULT_TOP_P",
    "DRAMA3_TTS_ENGINE_NAME",
    "DRAMA3_MODEL_IDS",
    "DRAMA3_V1_MODEL_IDS",
    "DRAMA3_V2_MODEL_IDS",
    "DRAMA3_TTS_MODEL_IDS",
    "DRAMA3_TTS_SAMPLE_RATE",
    "Drama3TTSEngine",
    "Drama3TTSError",
    "build_drama3_payload",
    "pcm_to_wav",
    "validate_drama3_wav",
]
