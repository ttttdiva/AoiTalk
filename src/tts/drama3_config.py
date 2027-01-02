"""Configuration policy for the local Drama3 TTS service.

The Drama3 service is deliberately kept outside AoiTalk.  This module owns
only the stable client-side contract: the loopback endpoint, model ids and
the character voice parameter names.  In particular, generated voice cache
state belongs to the service and is never persisted or cached here.
"""

from __future__ import annotations

import ipaddress
import math
import os
from collections.abc import Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


DRAMA3_TTS_ENGINE_NAME = "drama3_tts"
DRAMA3_DEFAULT_BASE_URL = "http://127.0.0.1:18767"
DRAMA3_DEFAULT_MODEL = "drama3-small"
DRAMA3_V1_MODEL_IDS = ("drama3-small", "drama3-q4_k", "drama3-q5_k")
DRAMA3_V2_DEFAULT_BASE_URL = "http://127.0.0.1:18768"
DRAMA3_V2_DEFAULT_MODEL = "drama3-v2-q4_k"
DRAMA3_V2_MODEL_IDS = ("drama3-v2-q4_k",)
DRAMA3_MODEL_IDS = (*DRAMA3_V1_MODEL_IDS, *DRAMA3_V2_MODEL_IDS)
DRAMA3_DEFAULT_RESPONSE_FORMAT = "wav"
DRAMA3_DEFAULT_TEMPERATURE = 1.0
DRAMA3_DEFAULT_TOP_K = 30
DRAMA3_DEFAULT_TOP_P = 0.9
DRAMA3_V2_DEFAULT_TEMPERATURE = 0.7
DRAMA3_V2_DEFAULT_TOP_K = 30
DRAMA3_V2_DEFAULT_TOP_P = 0.7
DRAMA3_SEED_MAX = 2**53 - 1
DRAMA3_TOP_K_MIN = 1
DRAMA3_TOP_K_MAX = 4097
DRAMA3_REFERENCE_WAVS_MAX = 32
DRAMA3_VOICE_SUFFIX = ".voice.gguf"
DRAMA3_SAMPLE_RATE = 44100
DRAMA3_CHANNELS = 1
DRAMA3_SAMPLE_WIDTH = 2

# Verbose aliases follow the existing Gemini/Irodori naming convention and
# keep client/API imports stable if callers prefer an engine-qualified name.
DRAMA3_TTS_DEFAULT_BASE_URL = DRAMA3_DEFAULT_BASE_URL
DRAMA3_TTS_DEFAULT_MODEL = DRAMA3_DEFAULT_MODEL
DRAMA3_TTS_DEFAULT_TEMPERATURE = DRAMA3_DEFAULT_TEMPERATURE
DRAMA3_TTS_DEFAULT_TOP_K = DRAMA3_DEFAULT_TOP_K
DRAMA3_TTS_DEFAULT_TOP_P = DRAMA3_DEFAULT_TOP_P
DRAMA3_TTS_MODEL_IDS = DRAMA3_MODEL_IDS
DRAMA3_TTS_SAMPLE_RATE = DRAMA3_SAMPLE_RATE

_DRAMA3_ENV_ALIASES = {
    "base_url": (
        "AOITALK_DRAMA3_BASE_URL",
        "AOITALK_DRAMA3_URL",
        "DRAMA3_TTS_BASE_URL",
        "DRAMA3_TTS_URL",
        "DRAMA3_BASE_URL",
    ),
    "launcher": ("AOITALK_DRAMA3_LAUNCHER", "DRAMA3_TTS_LAUNCHER", "DRAMA3_LAUNCHER"),
    "model": ("AOITALK_DRAMA3_MODEL", "DRAMA3_TTS_MODEL", "DRAMA3_MODEL"),
    "timeout": ("AOITALK_DRAMA3_TIMEOUT", "DRAMA3_TTS_TIMEOUT"),
    "startup_timeout": (
        "AOITALK_DRAMA3_STARTUP_TIMEOUT",
        "DRAMA3_TTS_STARTUP_TIMEOUT",
    ),
    "auto_start": ("AOITALK_DRAMA3_AUTO_START", "DRAMA3_TTS_AUTO_START"),
}

_DRAMA3_V2_ENV_ALIASES = {
    "base_url": (
        "AOITALK_DRAMA3_V2_BASE_URL",
        "AOITALK_DRAMA3_V2_URL",
        "DRAMA3_TTS_V2_BASE_URL",
        "DRAMA3_TTS_V2_URL",
        "DRAMA3_V2_BASE_URL",
    ),
    "launcher": (
        "AOITALK_DRAMA3_V2_LAUNCHER",
        "DRAMA3_TTS_V2_LAUNCHER",
        "DRAMA3_V2_LAUNCHER",
    ),
    "startup_timeout": (
        "AOITALK_DRAMA3_V2_STARTUP_TIMEOUT",
        "DRAMA3_TTS_V2_STARTUP_TIMEOUT",
    ),
    "auto_start": (
        "AOITALK_DRAMA3_V2_AUTO_START",
        "DRAMA3_TTS_V2_AUTO_START",
    ),
    "temperature": (
        "AOITALK_DRAMA3_V2_TEMPERATURE",
        "DRAMA3_TTS_V2_TEMPERATURE",
    ),
    "top_p": (
        "AOITALK_DRAMA3_V2_TOP_P",
        "DRAMA3_TTS_V2_TOP_P",
    ),
    "top_k": (
        "AOITALK_DRAMA3_V2_TOP_K",
        "DRAMA3_TTS_V2_TOP_K",
    ),
}


def _config_mapping(config: Any) -> Mapping[str, Any]:
    if isinstance(config, Mapping):
        value = config.get("tts_settings", {})
    else:
        getter = getattr(config, "get", None)
        try:
            value = getter("tts_settings", {}) if callable(getter) else {}
        except Exception:
            value = {}
    if not isinstance(value, Mapping):
        return {}
    drama3 = value.get(DRAMA3_TTS_ENGINE_NAME, {})
    return drama3 if isinstance(drama3, Mapping) else {}


def drama3_settings_from_config(config: Any = None) -> dict[str, Any]:
    """Return a detached Drama3 settings mapping from a Config or dict."""

    return dict(_config_mapping(config))


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def is_loopback_drama3_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_drama3_base_url(value: Any, default: str = DRAMA3_DEFAULT_BASE_URL) -> str:
    """Canonicalize a configurable HTTP(S) service URL.

    The shipped default is loopback.  A deployment may deliberately point at
    another HTTP(S) endpoint, but credentials, query strings and fragments are
    never accepted in this base URL.  Launcher startup remains loopback-only.
    """

    text = str(value or default).strip().rstrip("/")
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        raise ValueError("Drama3 TTS service URL is invalid") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Drama3 TTS service URL is invalid")
    return text


def is_drama3_v2_model(value: Any) -> bool:
    """Return whether ``value`` identifies a Drama-3-Japanese-v2 model."""

    return str(value or "").strip() in DRAMA3_V2_MODEL_IDS


def drama3_default_generation_settings(model: Any = DRAMA3_DEFAULT_MODEL) -> dict[str, Any]:
    """Return the recommended sampler defaults for the selected Drama3 model."""

    if is_drama3_v2_model(model):
        return {
            "temperature": DRAMA3_V2_DEFAULT_TEMPERATURE,
            "top_k": DRAMA3_V2_DEFAULT_TOP_K,
            "top_p": DRAMA3_V2_DEFAULT_TOP_P,
        }
    return {
        "temperature": DRAMA3_DEFAULT_TEMPERATURE,
        "top_k": DRAMA3_DEFAULT_TOP_K,
        "top_p": DRAMA3_DEFAULT_TOP_P,
    }


def normalize_drama3_model(value: Any, default: str = DRAMA3_DEFAULT_MODEL) -> str:
    text = str(value or default).strip()
    if text not in DRAMA3_MODEL_IDS:
        raise ValueError(f"unsupported Drama3 model: {text}")
    return text


def normalize_drama3_response_format(
    value: Any,
    default: str = DRAMA3_DEFAULT_RESPONSE_FORMAT,
) -> str:
    text = str(value or default).strip().lower()
    if text not in {"wav", "pcm"}:
        raise ValueError("Drama3 response_format must be 'wav' or 'pcm'")
    return text


def normalize_drama3_voice(value: Any, *, base_dir: str | Path | None = None) -> str:
    """Return ``none`` or an absolute voice.gguf path.

    Relative paths are never accepted.  The service contract always receives
    an absolute path, avoiding ambiguity between an AoiTalk process and the
    service process.  ``base_dir`` is retained for call-site symmetry with
    reference assets but is intentionally not used for this field.
    """

    if value is None or not str(value).strip():
        return "none"
    text = str(value).strip()
    if text.casefold() == "none":
        return "none"
    path = Path(os.path.expandvars(text)).expanduser()
    if not path.is_absolute():
        raise ValueError("Drama3 voice path must be absolute")
    path = path.resolve(strict=False)
    if not str(path).casefold().endswith(DRAMA3_VOICE_SUFFIX):
        raise ValueError("Drama3 voice path must point to a .voice.gguf file")
    return str(path)


def normalize_drama3_reference_wavs(
    value: Any,
    *,
    base_dir: str | Path | None = None,
) -> list[dict[str, str]]:
    """Normalize reference audio entries and require every transcript."""

    if value is None:
        return []
    if isinstance(value, Mapping) or isinstance(value, (str, bytes)):
        raise ValueError("Drama3 reference_wavs must be a list of objects")
    if not isinstance(value, Sequence):
        raise ValueError("Drama3 reference_wavs must be a list of objects")
    if len(value) > DRAMA3_REFERENCE_WAVS_MAX:
        raise ValueError(
            f"Drama3 reference_wavs must contain at most {DRAMA3_REFERENCE_WAVS_MAX} items"
        )

    normalized: list[dict[str, str]] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, Mapping):
            raise ValueError(f"Drama3 reference_wavs[{index}] must be an object")
        raw_path = raw.get("path")
        transcript = raw.get("transcript")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError(f"Drama3 reference_wavs[{index}].path is required")
        path_text = raw_path.strip()
        if not path_text.casefold().endswith(".wav"):
            raise ValueError(f"Drama3 reference_wavs[{index}].path must be a WAV file")
        if not isinstance(transcript, str) or not transcript.strip():
            raise ValueError(
                f"Drama3 reference_wavs[{index}].transcript is required"
            )
        path = Path(os.path.expandvars(path_text)).expanduser()
        if not path.is_absolute():
            if base_dir is None:
                raise ValueError(
                    f"Drama3 reference_wavs[{index}].path must be absolute"
                )
            path = Path(base_dir).expanduser() / path
        normalized.append(
            # Preserve transcript content exactly; whitespace is only used for
            # the required/non-empty check above.
            {"path": str(path.resolve(strict=False)), "transcript": transcript}
        )
    return normalized


def normalize_drama3_generation_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize character/top-level generation fields without adding extras."""

    normalized: dict[str, Any] = {}
    if "seed" in settings and settings.get("seed") is not None:
        seed = settings.get("seed")
        if isinstance(seed, bool) or isinstance(seed, float):
            raise ValueError("Drama3 seed must be an integer")
        try:
            normalized_seed = int(seed)
        except (TypeError, ValueError) as exc:
            raise ValueError("Drama3 seed must be an integer") from exc
        if not 0 <= normalized_seed <= DRAMA3_SEED_MAX:
            raise ValueError("Drama3 seed must be between 0 and 2^53-1")
        normalized["seed"] = normalized_seed

    if "temperature" in settings and settings.get("temperature") is not None:
        if isinstance(settings.get("temperature"), bool):
            raise ValueError("Drama3 temperature must be a number")
        try:
            temperature = float(settings.get("temperature"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Drama3 temperature must be a number") from exc
        if not math.isfinite(temperature) or temperature <= 0.0:
            raise ValueError("Drama3 temperature must be finite and positive")
        normalized["temperature"] = temperature

    if "top_k" in settings and settings.get("top_k") is not None:
        raw_top_k = settings.get("top_k")
        if isinstance(raw_top_k, bool) or isinstance(raw_top_k, float):
            raise ValueError("Drama3 top_k must be an integer")
        try:
            top_k = int(raw_top_k)
        except (TypeError, ValueError) as exc:
            raise ValueError("Drama3 top_k must be an integer") from exc
        if not DRAMA3_TOP_K_MIN <= top_k <= DRAMA3_TOP_K_MAX:
            raise ValueError(
                f"Drama3 top_k must be between {DRAMA3_TOP_K_MIN} and {DRAMA3_TOP_K_MAX}"
            )
        normalized["top_k"] = top_k

    if "top_p" in settings and settings.get("top_p") is not None:
        if isinstance(settings.get("top_p"), bool):
            raise ValueError("Drama3 top_p must be a number")
        try:
            top_p = float(settings.get("top_p"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Drama3 top_p must be a number") from exc
        if not math.isfinite(top_p) or not 0.0 < top_p <= 1.0:
            raise ValueError("Drama3 top_p must be finite and between 0 and 1")
        normalized["top_p"] = top_p
    return normalized


def normalize_drama3_character_settings(
    parameters: Mapping[str, Any] | None,
    *,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Normalize the canonical ``voice_parameters`` Drama3 keys.

    Character persistence intentionally uses namespaced keys so existing
    Gemini/Irodori settings cannot be interpreted by this engine accidentally.
    The returned mapping uses request-oriented names consumed by the engine;
    ``drama3_reference_assets`` is converted to transcript-bearing
    ``reference_wavs`` without trimming transcript content.
    """

    source = parameters if isinstance(parameters, Mapping) else {}
    normalized: dict[str, Any] = {}
    if source.get("drama3_model") is not None:
        normalized["model"] = normalize_drama3_model(source.get("drama3_model"))
    # ``none`` is the character-level default.  Callers that also have a
    # top-level service voice can inspect key presence before overriding this
    # default; API/service callers need the explicit value for the reference
    # voice-vs-reference-wav exclusivity decision.
    normalized["voice"] = normalize_drama3_voice(
        source.get("drama3_voice"),
        base_dir=base_dir,
    )
    if source.get("drama3_emotion") is not None:
        emotion = source.get("drama3_emotion")
        if not isinstance(emotion, str):
            raise ValueError("Drama3 emotion tag must be a string")
        if emotion.strip():
            normalized["emotion"] = emotion

    generation = normalize_drama3_generation_settings(
        {
            "seed": source.get("drama3_seed"),
            "temperature": source.get("drama3_temperature"),
            "top_k": source.get("drama3_top_k"),
            "top_p": source.get("drama3_top_p"),
        }
    )
    normalized.update(generation)

    assets = source.get("drama3_reference_assets")
    if assets is not None:
        if isinstance(assets, (str, bytes, Mapping)) or not isinstance(assets, Sequence):
            raise ValueError("Drama3 reference assets must be a list")
        references: list[dict[str, Any]] = []
        for index, asset in enumerate(assets):
            if not isinstance(asset, Mapping):
                raise ValueError(f"Drama3 reference asset {index} is invalid")
            # Asset APIs may expose a server-owned absolute path as ``path``
            # or a repository-relative path as ``relative_path``.  Both are
            # normalized to the runtime request contract here.
            path = asset.get("path") or asset.get("absolute_path") or asset.get(
                "relative_path"
            )
            transcript = asset.get("transcript")
            references.append({"path": path, "transcript": transcript})
        normalized["reference_wavs"] = normalize_drama3_reference_wavs(
            references,
            base_dir=base_dir,
        )
    return normalized


def normalize_drama3_v2_settings(
    settings: MutableMapping[str, Any],
    *,
    default_startup_timeout: float = 30.0,
    default_auto_start: bool = False,
) -> bool:
    """Apply canonical defaults to the nested ``tts_settings.drama3_tts.v2`` mapping."""

    changed = False
    defaults: dict[str, Any] = {
        "base_url": DRAMA3_V2_DEFAULT_BASE_URL,
        "launcher": "",
        "startup_timeout": float(default_startup_timeout),
        "auto_start": bool(default_auto_start),
        "temperature": DRAMA3_V2_DEFAULT_TEMPERATURE,
        "top_p": DRAMA3_V2_DEFAULT_TOP_P,
        "top_k": DRAMA3_V2_DEFAULT_TOP_K,
    }
    for key, default in defaults.items():
        if key not in settings or settings.get(key) is None:
            settings[key] = default
            changed = True

    for key, names in _DRAMA3_V2_ENV_ALIASES.items():
        value = next((os.getenv(name, "").strip() for name in names if os.getenv(name)), "")
        if value:
            if settings.get(key) != value:
                settings[key] = value
                changed = True

    normalized_url = normalize_drama3_base_url(
        settings.get("base_url"),
        default=DRAMA3_V2_DEFAULT_BASE_URL,
    )
    if settings.get("base_url") != normalized_url:
        settings["base_url"] = normalized_url
        changed = True

    generation = normalize_drama3_generation_settings(
        {
            "temperature": settings.get("temperature"),
            "top_k": settings.get("top_k"),
            "top_p": settings.get("top_p"),
        }
    )
    for key, value in generation.items():
        if settings.get(key) != value:
            settings[key] = value
            changed = True

    try:
        startup_timeout = float(settings.get("startup_timeout"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Drama3 v2 startup_timeout must be a number") from exc
    if not math.isfinite(startup_timeout) or startup_timeout <= 0:
        raise ValueError("Drama3 v2 startup_timeout must be positive")
    if settings.get("startup_timeout") != startup_timeout:
        settings["startup_timeout"] = startup_timeout
        changed = True

    auto_start = _coerce_bool(settings.get("auto_start"), bool(default_auto_start))
    if settings.get("auto_start") != auto_start:
        settings["auto_start"] = auto_start
        changed = True

    return changed


def normalize_drama3_settings(settings: MutableMapping[str, Any]) -> bool:
    """Apply canonical defaults to one top-level Drama3 settings mapping."""

    changed = False
    defaults: dict[str, Any] = {
        "base_url": DRAMA3_DEFAULT_BASE_URL,
        "model": DRAMA3_DEFAULT_MODEL,
        "voice": "none",
        "response_format": DRAMA3_DEFAULT_RESPONSE_FORMAT,
        "temperature": DRAMA3_DEFAULT_TEMPERATURE,
        "top_k": DRAMA3_DEFAULT_TOP_K,
        "top_p": DRAMA3_DEFAULT_TOP_P,
        "timeout": 900.0,
        "startup_timeout": 30.0,
        "auto_start": False,
        "launcher": "",
    }
    for key, default in defaults.items():
        if key not in settings or (
            key in {"temperature", "top_k", "top_p"}
            and settings.get(key) is None
        ):
            settings[key] = default
            changed = True

    # Environment variables are deployment-time overrides.  They are read
    # here, once, so Config and direct engine construction share one policy.
    for key, names in _DRAMA3_ENV_ALIASES.items():
        value = next((os.getenv(name, "").strip() for name in names if os.getenv(name)), "")
        if value:
            if settings.get(key) != value:
                settings[key] = value
                changed = True

    settings["base_url"] = normalize_drama3_base_url(settings.get("base_url"))
    settings["model"] = normalize_drama3_model(settings.get("model"))
    settings["voice"] = normalize_drama3_voice(settings.get("voice"))
    settings["response_format"] = normalize_drama3_response_format(
        settings.get("response_format")
    )
    generation = normalize_drama3_generation_settings(settings)
    for key, value in generation.items():
        if settings.get(key) != value:
            settings[key] = value
            changed = True
    for key in ("timeout", "startup_timeout"):
        try:
            number = float(settings.get(key))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Drama3 {key} must be a number") from exc
        if not math.isfinite(number) or number <= 0:
            raise ValueError(f"Drama3 {key} must be positive")
        if settings.get(key) != number:
            settings[key] = number
            changed = True
    auto_start = _coerce_bool(settings.get("auto_start"), False)
    if settings.get("auto_start") != auto_start:
        settings["auto_start"] = auto_start
        changed = True

    raw_v2 = settings.get("v2")
    if raw_v2 is None:
        v2_settings: dict[str, Any] = {}
        settings["v2"] = v2_settings
        changed = True
    elif isinstance(raw_v2, MutableMapping):
        v2_settings = raw_v2
    elif isinstance(raw_v2, Mapping):
        v2_settings = dict(raw_v2)
        settings["v2"] = v2_settings
        changed = True
    else:
        raise ValueError("Drama3 v2 settings must be a mapping")
    if normalize_drama3_v2_settings(
        v2_settings,
        default_startup_timeout=settings["startup_timeout"],
        default_auto_start=settings["auto_start"],
    ):
        changed = True
    return changed


__all__ = [
    "DRAMA3_CHANNELS",
    "DRAMA3_DEFAULT_BASE_URL",
    "DRAMA3_DEFAULT_MODEL",
    "DRAMA3_DEFAULT_RESPONSE_FORMAT",
    "DRAMA3_DEFAULT_TEMPERATURE",
    "DRAMA3_DEFAULT_TOP_K",
    "DRAMA3_DEFAULT_TOP_P",
    "DRAMA3_MODEL_IDS",
    "DRAMA3_V1_MODEL_IDS",
    "DRAMA3_V2_DEFAULT_BASE_URL",
    "DRAMA3_V2_DEFAULT_MODEL",
    "DRAMA3_V2_DEFAULT_TEMPERATURE",
    "DRAMA3_V2_DEFAULT_TOP_K",
    "DRAMA3_V2_DEFAULT_TOP_P",
    "DRAMA3_V2_MODEL_IDS",
    "DRAMA3_SAMPLE_RATE",
    "DRAMA3_SAMPLE_WIDTH",
    "DRAMA3_REFERENCE_WAVS_MAX",
    "DRAMA3_SEED_MAX",
    "DRAMA3_TOP_K_MAX",
    "DRAMA3_TOP_K_MIN",
    "DRAMA3_VOICE_SUFFIX",
    "DRAMA3_TTS_DEFAULT_BASE_URL",
    "DRAMA3_TTS_DEFAULT_MODEL",
    "DRAMA3_TTS_DEFAULT_TEMPERATURE",
    "DRAMA3_TTS_DEFAULT_TOP_K",
    "DRAMA3_TTS_DEFAULT_TOP_P",
    "DRAMA3_TTS_ENGINE_NAME",
    "DRAMA3_TTS_MODEL_IDS",
    "DRAMA3_TTS_SAMPLE_RATE",
    "drama3_default_generation_settings",
    "drama3_settings_from_config",
    "is_drama3_v2_model",
    "is_loopback_drama3_url",
    "normalize_drama3_base_url",
    "normalize_drama3_character_settings",
    "normalize_drama3_generation_settings",
    "normalize_drama3_model",
    "normalize_drama3_reference_wavs",
    "normalize_drama3_response_format",
    "normalize_drama3_settings",
    "normalize_drama3_v2_settings",
    "normalize_drama3_voice",
]
