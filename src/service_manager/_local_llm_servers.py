"""ローカル OpenAI 互換 LLM サーバーの起動プラン群。

exo / MLX LM 各エンジンの「起動すべきか」の判定、起動引数・起動コマンドの構築、
ローカルサーバーの稼働確認、および exo / MLX LM / 汎用 llama.cpp の起動処理を
提供する。挙動は分割前の `service_manager.py` と同一（機械的移設）。

補足: オーケストレーションを担う `ensure_openai_compatible_local_server` /
`validate_openai_compatible_local_launch_selection` は、テストが
`service_manager.<名前>` を monkeypatch した状態でそれらの本体が実行される都合上、
パッケージ `__init__.py`（ファサード）側に定義している。
"""

import importlib.util
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

from src.runtime_paths import HOME_ROOT
from src.llm.basalt_profile import is_basalt_model
from src.llm.openai_compatible_local_profiles import (
    EXO_BASE_URL,
    FREETOKEN_DEFAULT_HOST,
    FREETOKEN_DEFAULT_PORT,
    FREETOKEN_DEFAULT_READINESS_TIMEOUT,
    freetoken_model_profile,
    LLAMA_CPP_DEFAULT_CONTEXT_SIZE,
    LLAMA_CPP_DEFAULT_GPU_LAYERS,
    LLAMA_CPP_DEFAULT_HOST,
    LLAMA_CPP_DEFAULT_PORT,
    LLAMA_CPP_DEFAULT_READINESS_TIMEOUT,
    llama_cpp_model_profile,
    llama_cpp_control_vector_metadata,
    llama_cpp_mtp_metadata,
    llama_cpp_mmproj_metadata,
    llama_cpp_required_capabilities,
    llama_cpp_speculative_metadata,
    llama_cpp_reasoning_effort_metadata,
    llama_cpp_thinking_mode,
    llama_cpp_profile_legacy_kind,
    MLX_LM_BASE_URL,
    managed_local_runtime_for_model,
    is_macos,
    local_server_profile_for_model,
    normalize_openai_compatible_base_url,
    openai_compatible_local_base_url,
)
from src.llm.deployment_resolver import resolve_llm_deployment
from src.services.local_llm_runtime_manager import (
    ManagedLocalRuntimeManager,
    llama_cpp_required_commit,
    recover_llama_cpp_profile_executable,
)
from src.services.local_llm_paths import (
    canonicalize_llama_cpp_model_root_override,
    default_llama_cpp_model_root,
    llama_cpp_profile_runtime_storage_key as _llama_cpp_profile_runtime_storage_key,
    llama_cpp_saved_profile_settings,
    llama_cpp_executable_setting,
    llama_cpp_model_discovery_roots,
    local_llm_storage_root,
    repository_root,
    resolve_llama_cpp_model_root,
    validate_managed_child,
)
from src.utils.logging_config import FILE_ONLY_LOG_EXTRA

from ._process_utils import (
    _IS_WINDOWS,
    _is_port_open,
    _models_log_dir,
    _track_child_process,
)

logger = logging.getLogger(__name__)

# Compatibility exports retained for the service-manager facade.  They are no
# longer used as ambient discovery fallbacks.
_DEFAULT_AI_ROOT = local_llm_storage_root()
_DEFAULT_DEV_ROOT = repository_root().parent
_DEFAULT_HOT_LLM_ROOT = default_llama_cpp_model_root()
_DEFAULT_MUSE_GLIMMER_MODEL_PATH = ""
_LLAMA_CPP_MIN_MUSE_GLIMMER_BUILD = int(
    (llama_cpp_model_profile("muse-glimmer-30b") or {}).get(
        "minimum_llama_cpp_build"
    )
    or 0
)
# These options are assembled from the nested runtime settings and must not be
# overridden by ``extra_args``.  Include the common short aliases accepted by
# llama.cpp as well as ``--name=value`` spellings.
_LLAMA_CPP_MANAGED_EXTRA_FLAGS = frozenset(
    {
        "--model",
        "-m",
        "--alias",
        "-a",
        "--host",
        "--port",
        "-p",
        "--ctx-size",
        "--context-size",
        "--n-ctx",
        "-c",
        "--n-gpu-layers",
        "--gpu-layers",
        "-ngl",
        "-n-gpu-layers",
        "--mmproj",
        "--mmproj-url",
        # MTP/speculative decoding is runtime-owned.  Users configure the
        # formal profile/runtime metadata instead of injecting
        # these flags through extra_args.
        "--spec-type",
        "--spec-draft-model",
        "--model-draft",
        "-md",
        "--spec-draft-hf",
        "--spec-draft-n-max",
        "--spec-draft-ngl",
        "-ngld",
        "--gpu-layers-draft",
        "--n-gpu-layers-draft",
        # Control vectors are likewise profile-owned: a user-supplied
        # vector/mode could silently change (or drop) the profile contract.
        "--control-vector",
        "--control-vector-scaled",
        "--control-vector-layer-range",
        "--cvec-mode",
    }
)

_FREETOKEN_MANAGED_EXTRA_FLAGS = frozenset(
    {
        "--model",
        "--host",
        "--port",
    }
)


# ``resolve_llama_cpp_runtime`` is used from the session/generation hot path.
# Keep the optional MTP CLI probe out of that path and reuse the result for the
# lifetime of this process.  The executable identity includes both its
# resolved path and enough stat information to invalidate a cached result when
# a binary is replaced in place.
_LLAMA_CPP_MTP_CAPABILITY_CACHE: dict[tuple[object, ...], bool | None] = {}
_LLAMA_CPP_MTP_CAPABILITY_CACHE_LOCK = threading.Lock()
# A probe may take up to five seconds.  Keep serialization scoped to one
# executable identity so an unrelated executable can be probed concurrently.
_LLAMA_CPP_MTP_CAPABILITY_PROBE_LOCKS: dict[tuple[object, ...], threading.Lock] = {}
_LLAMA_CPP_MTP_CAPABILITY_CACHE_MISSING = object()
# MTP's nested build/commit requirement is cached separately from the CLI
# feature probe.  This keeps runtime resolution side-effect free while making
# launch/preflight perform the expensive version check at most once per binary
# and contract.
_LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_CACHE: dict[
    tuple[object, ...], tuple[bool, str]
] = {}
_LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_CACHE_LOCK = threading.Lock()
_LLAMA_CPP_MTP_VARIANT_CACHE: dict[tuple[object, ...], str] = {}
_LLAMA_CPP_MTP_VARIANT_CACHE_LOCK = threading.Lock()
_LLAMA_CPP_MTP_VARIANT_NEGATIVE_CACHE: dict[
    tuple[object, ...], tuple[float, tuple[tuple[object, ...], ...], tuple[str, ...]]
] = {}
_LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_PROBE_LOCKS: dict[
    tuple[object, ...], threading.Lock
] = {}


def _llama_cpp_executable_identity(
    executable: str,
) -> tuple[object, ...] | None:
    """Return a cache key for one executable path and its current file identity.

    A missing/unstatable path has no reliable identity.  Returning ``None``
    keeps an inconclusive probe from being reused for a later binary that is
    installed at the same path.
    """

    value = str(executable or "").strip()
    candidate = Path(value).expanduser()
    # ``_resolve_llama_cpp_executable`` normally passes an absolute file path,
    # but resolving a command name here keeps direct capability queries safe as
    # well (and avoids conflating two PATH entries with the same basename).
    if not candidate.is_file():
        located = shutil.which(value)
        if located:
            candidate = Path(located)
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = candidate.absolute()
    try:
        stat = resolved.stat()
    except OSError:
        return None
    # ``normcase`` is a no-op on POSIX and folds drive/path case on Windows,
    # preventing equivalent spellings of one executable from probing twice.
    normalized_path = os.path.normcase(os.path.normpath(str(resolved)))
    return (
        normalized_path,
        int(getattr(stat, "st_dev", 0)),
        int(getattr(stat, "st_ino", 0)),
        int(getattr(stat, "st_size", 0)),
        int(getattr(stat, "st_mtime_ns", 0)),
        int(getattr(stat, "st_ctime_ns", 0)),
        int(getattr(stat, "st_mode", 0)),
    )


def _llama_cpp_mtp_cli_cached(executable: str) -> bool | None:
    """Return a previously probed capability without spawning a process."""

    identity = _llama_cpp_executable_identity(executable)
    if identity is None:
        return None
    with _LLAMA_CPP_MTP_CAPABILITY_CACHE_LOCK:
        cached = _LLAMA_CPP_MTP_CAPABILITY_CACHE.get(
            identity,
            _LLAMA_CPP_MTP_CAPABILITY_CACHE_MISSING,
        )
    return None if cached is _LLAMA_CPP_MTP_CAPABILITY_CACHE_MISSING else cached


def _llama_cpp_mtp_cli_cache_result(
    executable: str,
    capability: bool | None,
    *,
    identity: tuple[object, ...] | None,
) -> None:
    """Store a probe result, including ``None`` (an inconclusive probe).

    Callers that ran a process should pass the identity captured before the
    probe.  Recomputing it after a probe could associate an old result with a
    binary that was replaced in place while the process was running.
    """

    if identity is None:
        return
    with _LLAMA_CPP_MTP_CAPABILITY_CACHE_LOCK:
        _LLAMA_CPP_MTP_CAPABILITY_CACHE[identity] = capability


def _config_get(config: object | None, key: str, default: object = None) -> object:
    if config is None:
        return default

    getter = getattr(config, "get", None)
    if callable(getter):
        missing = object()
        try:
            direct = getter(key, missing)
            # A direct dotted key wins only when it really exists.  Plain
            # nested dictionaries return the sentinel for a missing dotted
            # key, after which traversal below resolves ``a.b`` correctly.
            if direct is not missing:
                return direct
        except TypeError:
            pass

    cursor: object = config
    for part in key.split("."):
        if isinstance(cursor, dict):
            if part not in cursor:
                return default
            cursor = cursor[part]
            continue

        value = getattr(cursor, part, None)
        if value is None:
            return default
        cursor = value
    return cursor


def _config_bool(config: object | None, key: str, default: bool = False) -> bool:
    value = _config_get(config, key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _llama_cpp_raw_settings(config: object | None) -> dict[str, object]:
    """Return the nested llama.cpp settings without mutating the config."""

    raw = _config_get(config, "openai_compatible_local.llama_cpp", {})
    return dict(raw) if isinstance(raw, dict) else {}


_PROFILE_RUNTIME_SETTING_KEYS = (
    "model_path",
    "model_alias",
    "context_size",
    "extra_args",
    "gpu_layers",
    "reasoning_effort",
    "mtp_enabled",
    "auto_start",
    "readiness_timeout",
)


def _llama_cpp_profile_runtime_model_paths(raw: dict[str, object]) -> list[str]:
    """Return saved profile GGUF paths for discovery-root inference.

    ``profile_runtime`` has both a literal-safe encoded shape and a legacy
    dotted/nested shape.  Walking the mapping rather than assuming one key
    format keeps discovery compatible with both.  Only parent directories are
    used as roots; the saved path itself is never reused for another profile.
    """

    roots: list[str] = []
    seen: set[str] = set()

    def _walk(value: object) -> None:
        if not isinstance(value, dict):
            return
        model_path = value.get("model_path")
        if isinstance(model_path, (str, os.PathLike)) and str(model_path).strip():
            try:
                parent = Path(str(model_path)).expanduser().parent
                key = os.path.normcase(os.path.normpath(str(parent)))
            except (OSError, RuntimeError, ValueError):
                key = ""
                parent = None
            if key and key not in seen:
                seen.add(key)
                roots.append(str(parent))
        for child in value.values():
            _walk(child)

    _walk(raw.get("profile_runtime"))
    return roots


def _llama_cpp_discovery_roots(raw: dict[str, object]) -> list[Path]:
    """Return the single canonical root used for GGUF discovery.

    ``raw`` is retained as the historical helper signature; the shared path
    resolver supplies environment/config precedence and rejects unsafe roots.
    A monkeypatched ``_DEFAULT_HOT_LLM_ROOT`` remains a test-only explicit
    root, preserving the existing focused runtime tests without reintroducing
    ambient drive/home fallbacks in production.
    """

    settings = raw if isinstance(raw, dict) else {}
    config = {"openai_compatible_local": {"llama_cpp": settings}}
    roots = llama_cpp_model_discovery_roots(config, settings=settings)
    canonical_default = default_llama_cpp_model_root()
    explicit_configured = bool(
        str(settings.get("model_root") or "").strip()
        or str(settings.get("model_dir") or "").strip()
        or os.getenv("LLAMA_CPP_MODEL_ROOT")
        or os.getenv("AOITALK_LLAMA_CPP_MODEL_ROOT")
    )
    if _DEFAULT_HOT_LLM_ROOT != canonical_default and not explicit_configured:
        override = Path(_DEFAULT_HOT_LLM_ROOT)
        if override not in roots:
            roots.insert(0, override)
    return roots

def _llama_cpp_profile_runtime_key(
    model: str | None,
    *,
    model_profile: dict[str, object] | None = None,
) -> str:
    profile = model_profile or llama_cpp_model_profile(model)
    if profile:
        return str(profile.get("id") or profile.get("served_alias") or model or "").strip()
    return str(model or "").strip()


def _llama_cpp_profile_runtime_entry(settings: dict[str, object]) -> dict[str, object]:
    entry: dict[str, object] = {}
    for key in _PROFILE_RUNTIME_SETTING_KEYS:
        value = settings.get(key)
        if value is None or value == "":
            continue
        entry[key] = value
    if settings.get("model_root_source") == "profile":
        entry["model_root"] = settings["model_root"]
    return entry


def should_resolve_llama_cpp_runtime_for_engine_switch(
    config: object | None,
    *,
    model: str,
    llama_cpp_settings: dict[str, object] | None = None,
    next_profile: dict[str, object] | None = None,
    previous_runtime_managed: bool = False,
    profile_changed: bool = False,
) -> bool:
    """Return True only when nested llama.cpp runtime should be resolved/persisted."""

    model_id = str(model or "").strip()
    if not model_id or model_id.casefold() == "local-model" or is_basalt_model(model_id):
        return False
    if next_profile is not None:
        return True
    if llama_cpp_settings:
        return _llama_cpp_runtime_applies_to_selection(
            config,
            model_id,
            overrides=llama_cpp_settings,
        )
    if not profile_changed or not previous_runtime_managed:
        return False
    return _llama_cpp_runtime_applies_to_selection(
        config,
        model_id,
        overrides=llama_cpp_settings,
    )


def build_llama_cpp_profile_runtime_patch(
    config: object | None,
    *,
    model: str | None,
    settings: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> dict[str, object]:
    """Return config keys to persist per-profile runtime settings."""

    selected_model = _llama_cpp_selected_model(config, model)
    if selected_model.casefold() == "local-model":
        # local-model is an operator-owned external endpoint, not a persisted
        # llama.cpp profile.
        return {}
    model_profile = llama_cpp_model_profile(selected_model)
    profile_key = _llama_cpp_profile_runtime_key(
        selected_model,
        model_profile=model_profile,
    )
    if not profile_key:
        return {}
    resolved = settings or _llama_cpp_settings(
        config,
        model=selected_model,
        is_windows=is_windows,
    )
    entry = _llama_cpp_profile_runtime_entry(resolved)
    if not entry:
        return {}
    storage_key = _llama_cpp_profile_runtime_storage_key(profile_key)
    prefix = f"openai_compatible_local.llama_cpp.profile_runtime.{storage_key}"
    return {f"{prefix}.{field}": entry[field] for field in entry}


def _llama_cpp_previous_local_model(config: object | None) -> str:
    """Identity of the previous *local* selection, not the active cloud model.

    Cloud leftovers such as ``llm_model=gpt-4o`` must not be treated as a
    prior llama.cpp selection.  Fall back to ``llm_model`` only while the
    persisted provider is already ``openai_compatible_local``.
    """

    previous_model = str(
        _config_get(config, "openai_compatible_local.model", "") or ""
    ).strip()
    if previous_model:
        return previous_model
    provider = str(_config_get(config, "llm_provider", "") or "").strip().lower()
    if provider != "openai_compatible_local":
        return ""
    return str(_config_get(config, "llm_model", "") or "").strip()


def _llama_cpp_profile_id_from_path(model_path: str = "") -> str:
    if not str(model_path or "").strip():
        return ""
    profile = llama_cpp_model_profile(model_path=model_path)
    return str((profile or {}).get("id") or "").strip().casefold()


def _llama_cpp_profile_id_from_alias(model_alias: str = "") -> str:
    alias = str(model_alias or "").strip()
    if not alias:
        return ""
    profile = llama_cpp_model_profile(served_alias=alias)
    if profile is None:
        profile = llama_cpp_model_profile(alias)
    return str((profile or {}).get("id") or "").strip().casefold()


def _llama_cpp_leftover_profile_ids(
    *,
    model_path: str = "",
    model_alias: str = "",
) -> set[str]:
    """Profile ids implied by leftover nested path/alias, if any."""

    ids = {
        _llama_cpp_profile_id_from_path(model_path),
        _llama_cpp_profile_id_from_alias(model_alias),
    }
    ids.discard("")
    return ids


def _restore_llama_cpp_profile_runtime(
    raw: dict[str, object],
    model_profile: dict[str, object],
    *,
    override_keys: set[str],
) -> set[str]:
    profile_key = _llama_cpp_profile_runtime_key(
        str(model_profile.get("id") or ""),
        model_profile=model_profile,
    )
    if not profile_key:
        return set()
    saved = llama_cpp_saved_profile_settings(raw, profile_key)
    restored = set()
    preferred = set(model_profile.get("preferred_runtime_settings", ()))
    for field in _PROFILE_RUNTIME_SETTING_KEYS:
        if field in override_keys:
            continue
        if field == "readiness_timeout" and (
            "readiness_timeout_seconds" in override_keys
            or (field not in preferred and raw.get("readiness_timeout_seconds") not in (None, ""))
        ):
            continue
        if field not in preferred and raw.get(field) not in (None, ""):
            continue
        value = saved.get(field)
        if value is not None and value != "":
            raw[field] = value
            restored.add(field)
    return restored


def _llama_cpp_settings(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> dict[str, object]:
    """Normalize the generic llama-server runtime configuration.

    Values are intentionally resolved here (rather than through a shell) so
    Windows and Linux use exactly the same argument construction.  Explicit
    environment variables are useful for portable native launches and override
    persisted values; otherwise the nested API/config values are used.
    """

    raw = _llama_cpp_raw_settings(config)
    # Keep an untouched copy for ownership/migration checks.  ``overrides``
    # describe the target selection and must not make the previous model look
    # managed merely because the new request supplied a path or alias.
    previous_raw = dict(raw)
    if overrides:
        raw.update({key: value for key, value in overrides.items() if value is not None})
    selected_model = str(
        model
        or _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()
    # A known profile supplies only model-specific defaults.  Explicit API,
    # config, and environment values still win over profile defaults.
    model_profile = llama_cpp_model_profile(selected_model)
    previous_model = _llama_cpp_previous_local_model(config)
    previous_profile = llama_cpp_model_profile(previous_model)
    previous_alias = str(previous_raw.get("model_alias") or "").strip()
    previous_path = str(previous_raw.get("model_path") or "").strip()
    previous_runtime_managed = bool(
        previous_profile
        or (
            previous_model
            and previous_model.casefold() != "local-model"
            and (
                previous_alias
                or previous_path
                or (
                    str(os.getenv("LLAMA_CPP_MODEL_ALIAS") or "")
                    .strip()
                    .casefold()
                    == previous_model.casefold()
                )
            )
        )
    )
    previous_selection_id = str(
        previous_profile.get("id") if previous_profile else previous_model
    ).strip().casefold()
    target_selection_id = str(
        model_profile.get("id") if model_profile else selected_model
    ).strip().casefold()
    leftover_path_profile_id = _llama_cpp_profile_id_from_path(previous_path)
    leftover_alias_profile_id = _llama_cpp_profile_id_from_alias(previous_alias)
    leftover_profile_ids = _llama_cpp_leftover_profile_ids(
        model_path=previous_path,
        model_alias=previous_alias,
    )
    leftover_identity_split = bool(
        leftover_path_profile_id
        and leftover_alias_profile_id
        and leftover_path_profile_id != leftover_alias_profile_id
    )
    leftover_belongs_to_target_only = bool(
        target_selection_id and leftover_profile_ids == {target_selection_id}
    )
    leftover_belongs_to_other_profile = bool(
        leftover_profile_ids and target_selection_id not in leftover_profile_ids
    )
    # Keep leftovers that already belong to the *target* profile even when
    # previous identity is ``local-model`` or a cloud ``llm_model``.
    # Path/alias that resolve to two different profiles are inconsistent and
    # must not be kept just because one of them matches the target.
    # An unofficial GGUF filename that matches no profile is not a split;
    # a matching target alias may keep that leftover path.
    selection_changed = bool(
        previous_model and previous_selection_id != target_selection_id
    )
    previous_external_local = previous_model.casefold() == "local-model"
    should_strip_stale_runtime = False
    if leftover_identity_split:
        should_strip_stale_runtime = True
    elif leftover_belongs_to_target_only:
        should_strip_stale_runtime = False
    elif leftover_belongs_to_other_profile or (
        selection_changed
        and (previous_runtime_managed or model_profile or previous_external_local)
    ):
        should_strip_stale_runtime = True
    if should_strip_stale_runtime:
        # Do not carry a prior model's fixed alias/GGUF or profile defaults
        # into a new model during a hot switch.  Explicit request overrides
        # remain authoritative and are therefore retained.
        override_keys = set(overrides or {})
        for key in (
            "model_path",
            "model_alias",
            "context_size",
            "extra_args",
            "gpu_layers",
            "reasoning_effort",
            "mtp_enabled",
            "auto_start",
            "readiness_timeout",
            "readiness_timeout_seconds",
        ):
            if key not in override_keys:
                raw.pop(key, None)
        model_profile = llama_cpp_model_profile(selected_model)

    # Restore saved settings after a restart and when selecting another model.
    # Explicit request overrides always win over saved values.
    override_keys = set(overrides or {})
    restored_settings = set()
    if model_profile:
        restored_settings = _restore_llama_cpp_profile_runtime(
            raw,
            model_profile,
            override_keys=override_keys,
        )

    def _text(key: str, *env_names: str, default: str = "") -> str:
        env_value = next(
            (
                os.getenv(env_name)
                for env_name in env_names
                if os.getenv(env_name) is not None
                and str(os.getenv(env_name)).strip() != ""
            ),
            None,
        )
        if env_value is not None:
            return str(env_value).strip()
        raw_value = raw.get(key)
        if raw_value is not None and str(raw_value).strip() != "":
            return str(raw_value).strip()
        return str(default).strip()

    def _int(key: str, *env_names: str, default: int, allow_negative: bool = False) -> int:
        env_value = next(
            (
                os.getenv(env_name)
                for env_name in env_names
                if os.getenv(env_name) is not None
                and str(os.getenv(env_name)).strip() != ""
            ),
            None,
        )
        if env_value is not None:
            value: object = env_value
        else:
            raw_value = raw.get(key)
            if raw_value is not None and str(raw_value).strip() != "":
                value = raw_value
            else:
                return default
        try:
            parsed = int(str(value).strip())
        except (TypeError, ValueError):
            return default
        if parsed < 0 and not allow_negative:
            return default
        return parsed

    def _float(key: str, *env_names: str, default: float) -> float:
        value: object = next(
            (
                os.getenv(env_name)
                for env_name in env_names
                if os.getenv(env_name) is not None
                and str(os.getenv(env_name)).strip() != ""
            ),
            raw.get(key),
        )
        if (value is None or str(value).strip() == "") and key == "readiness_timeout":
            value = raw.get("readiness_timeout_seconds")
        try:
            parsed = float(str(value).strip())
        except (TypeError, ValueError):
            return default
        return parsed if parsed > 0 else default

    def _bool(key: str, *env_names: str, default: bool) -> bool:
        value: object = next(
            (
                os.getenv(env_name)
                for env_name in env_names
                if os.getenv(env_name) is not None
                and str(os.getenv(env_name)).strip() != ""
            ),
            raw.get(key),
        )
        if isinstance(value, bool):
            return value
        if value is None:
            return default
        normalized = str(value).strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
        return default

    executable, _executable_source = llama_cpp_executable_setting(raw.get("executable"))
    if (
        not executable
        and model_profile
        and _bool("auto_start", "LLAMA_CPP_AUTO_START", default=True)
    ):
        # Match the runtime manager's installed-binary selection. Falling
        # straight through to PATH could launch a different (e.g. Vulkan)
        # distribution despite an already prepared AoiTalk CUDA runtime.
        executable = ManagedLocalRuntimeManager(
            config,
        ).installed_managed_llama_cpp_executable(model_profile)
    model_path_env_names = ["LLAMA_CPP_MODEL_PATH"]
    if llama_cpp_profile_legacy_kind(model_profile) == "muse-glimmer":
        model_path_env_names.append("MUSE_GLIMMER_MODEL_PATH")
    model_path_from_environment = any(
        str(os.getenv(name) or "").strip() for name in model_path_env_names
    )
    model_path = _text(
        "model_path",
        *model_path_env_names,
        default=_DEFAULT_MUSE_GLIMMER_MODEL_PATH,
    )
    profile_key = str(model_profile["id"]) if model_profile else ""
    profile_root = llama_cpp_saved_profile_settings(raw, profile_key).get("model_root") if profile_key else None
    if str(profile_root or "").strip():
        model_root_resolution = resolve_llama_cpp_model_root(
            config, settings=raw, profile_id=profile_key
        )
    else:
        try:
            model_root_resolution = resolve_llama_cpp_model_root(config, settings=raw)
        except ValueError:
            # Preserve the recovery path for an invalid legacy global root.
            model_root_resolution = resolve_llama_cpp_model_root(config, explicit="")
    discovery_roots = [model_root_resolution.path]
    # Keep the historical module constant as a test/embedding seam only.
    # Production defaults point at the shared resolver root; a monkeypatched
    # value can still isolate legacy unit fixtures without becoming an
    # ambient workstation fallback.
    if (
        _DEFAULT_HOT_LLM_ROOT != default_llama_cpp_model_root()
        and model_root_resolution.source != "profile"
        and not (
            str(raw.get("model_root") or "").strip()
            or str(raw.get("model_dir") or "").strip()
            or os.getenv("LLAMA_CPP_MODEL_ROOT")
            or os.getenv("AOITALK_LLAMA_CPP_MODEL_ROOT")
        )
    ):
        model_root_resolution = resolve_llama_cpp_model_root(
            config,
            explicit=_DEFAULT_HOT_LLM_ROOT,
        )
        discovery_roots = [model_root_resolution.path]
    try:
        persisted_model_root = canonicalize_llama_cpp_model_root_override(
            raw.get("model_root"),
            create=False,
        )
    except ValueError:
        persisted_model_root = None

    # Registered-profile paths written under the repository-local managed
    # root are legacy managed state, not a durable operator override.  When an
    # external canonical root is configured, do not let that stale absolute
    # path silently keep loading weights from the checkout drive.  Arbitrary
    # external configured paths and explicit request/environment paths remain
    # authoritative.
    explicit_model_path = bool(
        model_path_from_environment
        or (overrides is not None and "model_path" in overrides)
    )
    if model_path and model_root_resolution.source == "profile":
        try:
            base_path = validate_managed_child(model_root_resolution.path, model_path)
            for shard in _llama_cpp_model_path_shards(model_profile, base_path):
                validate_managed_child(model_root_resolution.path, shard)
            model_path = str(base_path)
        except ValueError:
            if explicit_model_path:
                raise
            model_path = ""
    if (
        model_profile
        and str(model_path or "").strip()
        and not explicit_model_path
        and model_root_resolution.source in {
            "environment",
            "persisted",
            "legacy_config",
        }
    ):
        configured_path_profile = llama_cpp_model_profile(model_path=model_path)
        configured_profile_id = str(
            configured_path_profile.get("id") if configured_path_profile else ""
        ).strip().casefold()
        selected_profile_id = str(model_profile.get("id") or "").strip().casefold()
        try:
            configured_path = Path(str(model_path)).expanduser().resolve(strict=False)
            repository_managed_root = default_llama_cpp_model_root().resolve(strict=False)
            path_is_repository_managed = (
                configured_path == repository_managed_root
                or repository_managed_root in configured_path.parents
            )
        except (OSError, RuntimeError, ValueError):
            path_is_repository_managed = False
        if (
            configured_profile_id
            and configured_profile_id == selected_profile_id
            and path_is_repository_managed
        ):
            model_path = ""

    if not str(model_path or "").strip() and model_profile:
        try:
            discovered = _discover_llama_cpp_model_path(
                model_profile,
                roots=discovery_roots,
            )
        except TypeError as exc:
            # Keep lightweight integrations that monkeypatch the historical
            # one-argument helper working while the optional roots contract
            # rolls out.
            if "roots" not in str(exc):
                raise
            discovered = _discover_llama_cpp_model_path(model_profile)
        if discovered:
            model_path = discovered
    model_alias = _text(
        "model_alias",
        "LLAMA_CPP_MODEL_ALIAS",
        default=(
            str(model_profile.get("served_alias") or "")
            if model_profile
            else selected_model
        ),
    )
    if not model_alias:
        model_alias = (
            str(model_profile.get("served_alias") or "")
            if model_profile
            else selected_model
        )
    host = _text("host", "LLAMA_CPP_HOST", default=LLAMA_CPP_DEFAULT_HOST) or LLAMA_CPP_DEFAULT_HOST
    port = _int("port", "LLAMA_CPP_PORT", default=LLAMA_CPP_DEFAULT_PORT)
    context_size = _int(
        "context_size",
        "LLAMA_CPP_CONTEXT_SIZE",
        default=(
            int(model_profile.get("default_context_size"))
            if model_profile and model_profile.get("default_context_size")
            else LLAMA_CPP_DEFAULT_CONTEXT_SIZE
        ),
    )
    gpu_layers_default = (
        model_profile.get("default_gpu_layers")
        if model_profile and model_profile.get("default_gpu_layers") is not None
        else LLAMA_CPP_DEFAULT_GPU_LAYERS
    )
    # Keep the global environment value as a fallback when this profile has
    # no explicit layer count of its own.
    preferred_settings = (model_profile or {}).get("preferred_runtime_settings", ())
    profile_gpu_layers = (
        "gpu_layers" in preferred_settings
        and "gpu_layers" in override_keys.union(restored_settings)
    )
    gpu_layers_env = () if profile_gpu_layers else ("LLAMA_CPP_GPU_LAYERS",)
    gpu_layers_text = _text(
        "gpu_layers",
        *gpu_layers_env,
        default=str(gpu_layers_default),
    )
    if gpu_layers_text.casefold() == "auto":
        gpu_layers: int | str = "auto"
    else:
        try:
            gpu_layers = int(gpu_layers_text)
        except (TypeError, ValueError):
            default_text = str(gpu_layers_default).strip()
            if default_text.casefold() == "auto":
                gpu_layers = "auto"
            else:
                try:
                    gpu_layers = int(default_text)
                except (TypeError, ValueError):
                    gpu_layers = LLAMA_CPP_DEFAULT_GPU_LAYERS
    timeout = _float(
        "readiness_timeout",
        "readiness_timeout_seconds",
        "LLAMA_CPP_READINESS_TIMEOUT",
        default=float(
            model_profile.get("default_readiness_timeout", LLAMA_CPP_DEFAULT_READINESS_TIMEOUT)
            if model_profile else LLAMA_CPP_DEFAULT_READINESS_TIMEOUT
        ),
    )
    env_extra_args = os.getenv("LLAMA_CPP_EXTRA_ARGS")
    extra_args: object = (
        env_extra_args
        if env_extra_args is not None and env_extra_args.strip()
        else raw.get("extra_args")
    )
    profile_default_args = (
        list(model_profile.get("default_args") or [])
        if model_profile
        else []
    )
    if (
        extra_args is None
        or extra_args == ""
        or (
            isinstance(extra_args, (list, tuple))
            and not extra_args
            and profile_default_args
        )
    ):
        # An empty list is how the settings UI serializes an unset extra-args
        # field.  Preserve trusted profile defaults (for example LFM2.5's
        # ``--parallel 1``) instead of treating that serialization as an
        # explicit request to remove them.
        extra_args = profile_default_args if profile_default_args else ""
    if isinstance(extra_args, str):
        try:
            extra_args = shlex.split(
                extra_args,
                posix=not bool(is_windows if is_windows is not None else _IS_WINDOWS),
            )
        except ValueError as exc:
            raise RuntimeError(f"llama.cpp extra_args が不正です: {exc}") from exc
    if not isinstance(extra_args, (list, tuple)):
        raise RuntimeError("llama.cpp extra_args は配列または文字列で指定してください")
    normalized_extra_args = [str(item) for item in extra_args if str(item).strip()]
    default_parallel = None
    if model_profile and model_profile.get("default_parallel") not in (None, ""):
        raw_parallel = model_profile.get("default_parallel")
        if isinstance(raw_parallel, bool):
            raise RuntimeError("trusted llama.cpp profile has invalid default_parallel")
        try:
            parsed_parallel = int(raw_parallel)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RuntimeError(
                "trusted llama.cpp profile has invalid default_parallel"
            ) from exc
        if parsed_parallel <= 0:
            raise RuntimeError("trusted llama.cpp profile has invalid default_parallel")
        default_parallel = parsed_parallel
    effort_metadata = llama_cpp_reasoning_effort_metadata(profile=model_profile)
    configured_effort = str(raw.get("reasoning_effort") or "").strip().lower()
    reasoning_effort = (
        configured_effort
        if effort_metadata and configured_effort in effort_metadata["options"]
        else (str(effort_metadata["default"]) if effort_metadata else None)
    )
    # MTP is resolved strictly from profile metadata.  Unknown profiles and
    # the external local-model endpoint receive an inert projection so stale
    # settings cannot leak into a future managed launch.
    mtp_metadata = llama_cpp_mtp_metadata(profile=model_profile)
    if model_profile and mtp_metadata:
        mtp_enabled = _bool(
            "mtp_enabled",
            default=bool(mtp_metadata.get("default_enabled")),
        )
        mtp_resolution = _resolve_llama_cpp_mtp(
            model_profile,
            enabled=mtp_enabled,
            base_model_path=model_path,
            discovery_roots=discovery_roots,
        )
        if model_root_resolution.source == "profile":
            for key in ("artifact_path", "variant_model_path"):
                if path := mtp_resolution.get(key):
                    validate_managed_child(model_root_resolution.path, path)
    else:
        mtp_enabled = False
        mtp_resolution = {
            "supported": False,
            "available": False,
            "status": "not_applicable" if selected_model.casefold() == "local-model" else "unavailable",
            "reason": (
                "local-modelは外部OpenAI互換serverのため、AoiTalkはMTPを管理しません。"
                if selected_model.casefold() == "local-model"
                else "選択したllama.cpp profileに互換性のあるMTP artifactがありません。"
            ),
            "artifact_path": "",
            "variant_model_path": "",
            "mode": "unavailable",
        }
    return {
        "executable": executable,
        "model_path": model_path,
        "model_root": str(model_root_resolution.path),
        "model_root_default": str(model_root_resolution.default),
        "model_root_override": str(persisted_model_root or ""),
        "model_root_source": model_root_resolution.source,
        "model_alias": model_alias,
        "host": host,
        "port": port,
        "context_size": context_size,
        "gpu_layers": gpu_layers,
        "extra_args": normalized_extra_args,
        "default_parallel": default_parallel,
        "auto_start": _bool("auto_start", "LLAMA_CPP_AUTO_START", default=True),
        "readiness_timeout": timeout,
        "reasoning_effort": reasoning_effort,
        # User-controlled settings are deliberately limited to these two
        # persisted keys.  Availability/status/reason are computed below and
        # must never be restored from profile_runtime.
        "mtp_enabled": mtp_enabled,
        # Read-only resolved path; user input is intentionally not accepted.
        "mtp_model_path": str(mtp_resolution.get("artifact_path") or ""),
        "mtp_supported": bool(mtp_resolution.get("supported")),
        "mtp_available": bool(mtp_resolution.get("available")),
        "mtp_status": str(mtp_resolution.get("status") or "unavailable"),
        "mtp_reason": str(mtp_resolution.get("reason") or ""),
        "mtp_artifact_path": str(mtp_resolution.get("artifact_path") or ""),
        "mtp_resolved_model_path": str(mtp_resolution.get("artifact_path") or ""),
        "mtp_variant_model_path": str(
            mtp_resolution.get("variant_model_path") or ""
        ),
        "mtp_mode": str(mtp_resolution.get("mode") or "unavailable"),
        # Read-only metadata consumed by catalog/UI and version validation.
        "profile_id": str(model_profile.get("id") or "") if model_profile else "",
        "minimum_llama_cpp_build": (
            model_profile.get("minimum_llama_cpp_build") if model_profile else None
        ),
        "reasoning_tools_minimum_llama_cpp_build": (
            model_profile.get("reasoning_tools_minimum_llama_cpp_build")
            if model_profile
            else None
        ),
        "required_args": list(model_profile.get("required_args") or [])
        if model_profile
        else [],
        "jinja_required": bool(model_profile.get("jinja_required"))
        if model_profile
        else False,
        "native_context_length": (
            (
                model_profile.get("native_context_size")
                or model_profile.get("native_context_length")
            )
            if model_profile
            else None
        ),
        "native_context_size": (
            model_profile.get("native_context_size") if model_profile else None
        ),
    }


def _llama_cpp_mtp_runtime_fields(settings: dict[str, object]) -> dict[str, object]:
    """Project computed MTP fields alongside canonical runtime state."""

    return {
        "mtp_enabled": bool(settings.get("mtp_enabled")),
        "mtp_supported": bool(settings.get("mtp_supported")),
        "mtp_available": bool(settings.get("mtp_available")),
        "mtp_status": str(settings.get("mtp_status") or "unavailable"),
        "mtp_reason": str(settings.get("mtp_reason") or ""),
        "mtp_artifact_path": str(settings.get("mtp_artifact_path") or ""),
        "mtp_resolved_model_path": str(
            settings.get("mtp_resolved_model_path")
            or settings.get("mtp_artifact_path")
            or ""
        ),
        "mtp_variant_model_path": str(
            settings.get("mtp_variant_model_path") or ""
        ),
        "mtp_mode": str(settings.get("mtp_mode") or "unavailable"),
    }


def _llama_cpp_mtp_cli_supported(executable: str) -> bool | None:
    """Best-effort capability probe for MTP argv support.

    A build number cannot be inferred reliably from all packaged binaries.
    When ``--help`` explicitly omits the MTP flags, callers can fall back to
    base-only launch instead of making this optimization a hard failure. If
    the executable cannot be probed (for example a test/dummy path), return
    ``None`` and preserve the existing launch behavior.  The result is cached
    by executable identity, so repeated calls never synchronously spawn the
    same ``--help`` probe.
    """

    identity = _llama_cpp_executable_identity(executable)
    if identity is None:
        # Do not cache a result when the executable cannot be stat'ed.  There
        # is no stable identity to distinguish a later binary at this path.
        try:
            result = subprocess.run(
                [executable, "--help"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None
        output = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
        return (
            None
            if not output.strip()
            else bool(getattr(result, "returncode", 0) == 0)
            and "--spec-type" in output
            and "draft-mtp" in output
        )

    # Only the short cache/lock-map operations use the global lock.  The
    # potentially five-second subprocess is serialized by an identity-scoped
    # lock, so unrelated executables do not block each other.
    with _LLAMA_CPP_MTP_CAPABILITY_CACHE_LOCK:
        cached = _LLAMA_CPP_MTP_CAPABILITY_CACHE.get(
            identity,
            _LLAMA_CPP_MTP_CAPABILITY_CACHE_MISSING,
        )
        probe_lock = _LLAMA_CPP_MTP_CAPABILITY_PROBE_LOCKS.setdefault(
            identity,
            threading.Lock(),
        )
    if cached is not _LLAMA_CPP_MTP_CAPABILITY_CACHE_MISSING:
        return cached

    with probe_lock:
        # Another caller may have completed the probe while this caller was
        # waiting for the per-identity lock.
        with _LLAMA_CPP_MTP_CAPABILITY_CACHE_LOCK:
            cached = _LLAMA_CPP_MTP_CAPABILITY_CACHE.get(
                identity,
                _LLAMA_CPP_MTP_CAPABILITY_CACHE_MISSING,
            )
        if cached is not _LLAMA_CPP_MTP_CAPABILITY_CACHE_MISSING:
            return cached
        try:
            result = subprocess.run(
                [executable, "--help"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeError):
            capability: bool | None = None
        else:
            output = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
            capability = (
                None
                if not output.strip()
                else bool(getattr(result, "returncode", 0) == 0)
                and "--spec-type" in output
                and "draft-mtp" in output
            )
        with _LLAMA_CPP_MTP_CAPABILITY_CACHE_LOCK:
            _LLAMA_CPP_MTP_CAPABILITY_CACHE[identity] = capability
        return capability


def _llama_cpp_mtp_runtime_compatibility(
    settings: dict[str, object],
    executable: str,
    *,
    model_profile: dict[str, object] | None = None,
    probe: bool = True,
) -> tuple[bool | None, str]:
    """Validate only the nested MTP runtime requirement.

    The profile's top-level minimum build is deliberately not consulted here;
    it is validated by the ordinary base launch path.  ``probe=False`` is
    used by hot-path runtime resolution and only reports a previously cached
    result, preserving that resolver's no-subprocess contract.
    """

    profile = model_profile
    if profile is None:
        profile_id = str(settings.get("profile_id") or "").strip()
        profile = llama_cpp_model_profile(profile_id) if profile_id else None
    metadata = llama_cpp_mtp_metadata(profile=profile)
    if not metadata:
        return True, ""
    minimum_raw = metadata.get("minimum_llama_cpp_build")
    try:
        minimum = int(minimum_raw) if minimum_raw not in (None, "") else None
    except (TypeError, ValueError):
        minimum = None
    required_commit = str(metadata.get("required_llama_cpp_commit") or "").strip()
    if minimum is None and not required_commit:
        return True, ""

    identity = _llama_cpp_executable_identity(executable)
    cache_key: tuple[object, ...] | None = None
    probe_lock: threading.Lock | None = None
    if identity is not None:
        cache_key = (identity, minimum, required_commit.casefold())
        with _LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_CACHE_LOCK:
            cached = _LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_CACHE.get(cache_key)
            probe_lock = _LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_PROBE_LOCKS.setdefault(
                cache_key,
                threading.Lock(),
            )
        if cached is not None:
            return cached
    if not probe:
        return None, ""

    if probe_lock is not None:
        probe_lock.acquire()
        try:
            with _LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_CACHE_LOCK:
                cached = _LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_CACHE.get(cache_key)
            if cached is not None:
                return cached
            result = _llama_cpp_mtp_runtime_compatibility_probe(
                settings,
                executable,
                profile=profile,
                minimum=minimum,
                required_commit=required_commit,
                identity=identity,
            )
            if _llama_cpp_executable_identity(executable) == identity:
                with _LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_CACHE_LOCK:
                    _LLAMA_CPP_MTP_RUNTIME_COMPATIBILITY_CACHE[cache_key] = result
            return result
        finally:
            probe_lock.release()

    return _llama_cpp_mtp_runtime_compatibility_probe(
        settings,
        executable,
        profile=profile,
        minimum=minimum,
        required_commit=required_commit,
        identity=None,
    )


def _llama_cpp_mtp_runtime_compatibility_probe(
    settings: dict[str, object],
    executable: str,
    *,
    profile: dict[str, object] | None,
    minimum: int | None,
    required_commit: str,
    identity: tuple[object, ...] | None,
) -> tuple[bool, str]:
    """Run one nested requirement check after its per-binary lock is held."""

    label = str(profile.get("label") or settings.get("profile_id") or "llama.cpp")
    try:
        _validate_llama_cpp_version(
            executable,
            minimum_build=minimum,
            model_label=f"{label} MTP",
            required_commit=required_commit or None,
        )
    except Exception as exc:
        reason = (
            f"MTP向けllama.cpp runtime要件を満たしません。"
            f"期待値: {('b' + str(minimum) + '以上') if minimum is not None else ''}"
            f"{(' commit ' + required_commit) if required_commit else ''}。"
            f"実行結果: {exc}"
        )
        result = (False, reason)
    else:
        result = (True, "")
    if identity is not None and _llama_cpp_executable_identity(executable) != identity:
        return (
            False,
            "MTP runtime検証中にllama-server executableが置換されたため、"
            "MTPを無効化して本体を通常モードで起動します。",
        )
    return result


def _llama_cpp_settings_with_mtp_cli_capability(
    settings: dict[str, object],
    executable: str,
    *,
    probe: bool = True,
    model_profile: dict[str, object] | None = None,
) -> dict[str, object]:
    """Project explicit CLI incompatibility without blocking base startup.

    Launch/preflight callers use the default ``probe=True`` and therefore
    populate the process-global capability cache exactly once.  Runtime
    resolution passes ``probe=False`` so an unprobed executable remains
    unknown and this side-effect-free hot path never spawns ``--help``.
    """

    if not bool(settings.get("mtp_enabled")) or not bool(settings.get("mtp_available")):
        return settings
    probe_identity = _llama_cpp_executable_identity(executable) if probe else None
    capability = (
        _llama_cpp_mtp_cli_supported(executable)
        if probe
        else _llama_cpp_mtp_cli_cached(executable)
    )
    # Tests/integrations may replace the probe function.  Persist that result
    # too, so a subsequent side-effect-free resolution observes the same
    # capability without calling the replacement again.
    if probe:
        _llama_cpp_mtp_cli_cache_result(
            executable,
            capability,
            identity=probe_identity,
        )
        if (
            probe_identity is not None
            and _llama_cpp_executable_identity(executable) != probe_identity
        ):
            adjusted = dict(settings)
            adjusted["mtp_available"] = False
            adjusted["mtp_status"] = "unsupported_build"
            adjusted["mtp_reason"] = (
                "MTP capability確認中にllama-server executableが置換されたため、"
                "MTPを無効化して本体を通常モードで起動します。"
            )
            adjusted["mtp_variant_model_path"] = ""
            adjusted["mtp_artifact_path"] = ""
            adjusted["mtp_resolved_model_path"] = ""
            adjusted["mtp_model_path"] = ""
            return adjusted
    metadata = llama_cpp_mtp_metadata(
        profile=model_profile
        or llama_cpp_model_profile(str(settings.get("profile_id") or ""))
    )
    has_nested_requirement = bool(
        metadata
        and (
            metadata.get("minimum_llama_cpp_build") not in (None, "")
            or str(metadata.get("required_llama_cpp_commit") or "").strip()
        )
    )
    if capability is not False:
        # Legacy companion profiles retain the historical behaviour for
        # lightweight/test executables when a help probe is inconclusive.
        # Flash-Next's nested PR/build contract is stricter: an unknown CLI
        # capability or uncached runtime check must never select a derived
        # four-shard variant on an arbitrary binary.
        if capability is None:
            if not has_nested_requirement:
                return settings
            compatible, reason = _llama_cpp_mtp_runtime_compatibility(
                settings,
                executable,
                model_profile=model_profile,
                probe=probe,
            )
            if compatible is True:
                reason = (
                    "llama-serverの--spec-type draft-mtp capabilityを確認できないため、"
                    "MTPを無効化して本体を通常モードで起動します。"
                )
            elif compatible is None:
                reason = (
                    "MTP向けllama-serverのruntime要件を未確認のため、"
                    "MTPを無効化して本体を通常モードで起動します。"
                )
            adjusted = dict(settings)
            adjusted["mtp_available"] = False
            adjusted["mtp_status"] = "unsupported_build"
            adjusted["mtp_reason"] = reason
            adjusted["mtp_variant_model_path"] = ""
            adjusted["mtp_artifact_path"] = ""
            adjusted["mtp_resolved_model_path"] = ""
            adjusted["mtp_model_path"] = ""
            return adjusted
        compatible, reason = _llama_cpp_mtp_runtime_compatibility(
            settings,
            executable,
            model_profile=model_profile,
            probe=probe,
        )
        if compatible is True or (compatible is None and not has_nested_requirement):
            return settings
        adjusted = dict(settings)
        adjusted["mtp_available"] = False
        adjusted["mtp_status"] = "unsupported_build"
        adjusted["mtp_reason"] = reason or (
            "MTP向けllama.cpp runtime要件を未確認のため、"
            "MTPを無効化して本体を通常モードで起動します。"
        )
        adjusted["mtp_variant_model_path"] = ""
        adjusted["mtp_artifact_path"] = ""
        adjusted["mtp_resolved_model_path"] = ""
        adjusted["mtp_model_path"] = ""
        logger.warning("MTP runtime compatibility check failed: %s", reason)
        return adjusted
    adjusted = dict(settings)
    adjusted["mtp_available"] = False
    adjusted["mtp_status"] = "unsupported_build"
    cli_reason = (
        "llama-serverが--spec-type draft-mtpを提供しないため、"
        "MTPを無効化して本体を通常モードで起動します。"
    )
    if has_nested_requirement:
        compatible, runtime_reason = _llama_cpp_mtp_runtime_compatibility(
            settings,
            executable,
            model_profile=model_profile,
            probe=probe,
        )
        if runtime_reason:
            cli_reason = f"{cli_reason} {runtime_reason}"
        elif compatible is not True:
            expected = []
            if metadata and metadata.get("minimum_llama_cpp_build") not in (None, ""):
                expected.append(f"b{metadata['minimum_llama_cpp_build']}以上")
            if metadata and metadata.get("required_llama_cpp_commit"):
                expected.append(
                    f"commit {metadata['required_llama_cpp_commit']}"
                )
            if expected:
                cli_reason = f"{cli_reason} MTP runtime期待値: {' / '.join(expected)}。"
    adjusted["mtp_reason"] = cli_reason
    adjusted["mtp_variant_model_path"] = ""
    adjusted["mtp_artifact_path"] = ""
    adjusted["mtp_resolved_model_path"] = ""
    adjusted["mtp_model_path"] = ""
    logger.warning(
        "llama-server does not advertise draft-mtp; starting the base model without MTP"
    )
    return adjusted


def resolve_llama_cpp_runtime(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> dict[str, object]:
    """Resolve one canonical llama.cpp runtime contract and readiness state.

    Every caller that needs to decide whether a registered profile is usable
    should consume this projection instead of independently interpreting the
    nested settings.  Resolution is side-effect free: GGUF discovery is
    read-only and executable/version checks are deferred to launch, while the
    returned ``error`` is suitable for preflight/UI diagnostics.

    ``local-model`` is intentionally represented as ``external`` even when a
    stale nested ``llama_cpp`` mapping remains in the persisted config.  This
    keeps operator-owned OpenAI-compatible endpoints from being hijacked by a
    previous managed profile.
    """

    selected_model = _llama_cpp_selected_model(config, model)
    deployment = resolve_llm_deployment(config)
    external_operator_router = bool(
        deployment is not None
        and deployment.backend == "external"
        and deployment.effective_provider == "openai_compatible_local"
    )
    external = selected_model.casefold() == "local-model"
    active_provider = str(_config_get(config, "llm_provider", "") or "").strip().lower()
    explicit_target_model = bool(str(model or "").strip())
    has_nested_runtime = bool(
        _config_get(config, "openai_compatible_local.llama_cpp", None)
    )
    # A persisted local runtime may remain nested while the global engine has
    # switched back to a cloud provider.  Do not let catalog/global checks
    # inherit that stale profile.  Request-scoped target configs explicitly
    # pass a model (or runtime overrides), so they remain eligible even when
    # the persisted global provider is cloud-based.
    runtime_context_applies = bool(
        active_provider == "openai_compatible_local"
        or (
            not active_provider
            and (has_nested_runtime or bool(overrides))
        )
        or (
            active_provider
            and active_provider != "openai_compatible_local"
            and (explicit_target_model or bool(overrides))
        )
    )
    applies = bool(
        not external
        and not external_operator_router
        # Lightweight provider clients in unit/schema paths may carry only a
        # model name and no provider/runtime config.  They use the generic
        # OpenAI-compatible transport and must not be forced through a
        # managed llama.cpp preflight solely because the model ID is known.
        and runtime_context_applies
        and _llama_cpp_runtime_applies_to_selection(
            config,
            selected_model,
            overrides=overrides,
            is_windows=is_windows,
        )
    )
    settings = _llama_cpp_settings(
        config,
        model=selected_model,
        overrides=overrides,
        is_windows=is_windows,
    )
    profile = _llama_cpp_profile_for_selection(
        selected_model,
        model_alias=str(settings.get("model_alias") or ""),
        model_path=str(settings.get("model_path") or ""),
    )
    # Path validation must use the explicitly selected profile, not a profile
    # inferred from a stale/wrong GGUF filename.  Unknown/custom selections
    # therefore keep their permissive path contract.
    selected_profile = llama_cpp_model_profile(selected_model)
    managed = bool(
        applies
        and _llama_cpp_is_managed_selection(
            config,
            selected_model,
            settings,
            overrides=overrides,
        )
    )
    auto_start = bool(settings.get("auto_start"))
    model_path = str(settings.get("model_path") or "").strip()
    raw = _llama_cpp_raw_settings(config)
    raw_path = str(raw.get("model_path") or "").strip()
    env_path = str(
        os.getenv("LLAMA_CPP_MODEL_PATH")
        or (
            os.getenv("MUSE_GLIMMER_MODEL_PATH")
            if llama_cpp_profile_legacy_kind(profile) == "muse-glimmer"
            else ""
        )
        or ""
    ).strip()
    path_source = (
        "configured"
        if model_path and raw_path and Path(raw_path).expanduser() == Path(model_path).expanduser()
        else "environment"
        if model_path and env_path
        else "discovered"
        if model_path and not raw_path and not env_path
        else "configured"
        if model_path and raw_path
        else "missing"
    )

    declared_shards = (
        selected_profile.get("gguf_filenames")
        if isinstance(selected_profile, dict)
        else None
    )
    if (
        managed
        and auto_start
        and model_path
        and isinstance(declared_shards, (list, tuple))
        and declared_shards
    ):
        shard_paths = _llama_cpp_model_path_shards(selected_profile, model_path)
        missing_shards = [
            path.name
            for path in shard_paths
            if not path.is_file()
        ]
        if not shard_paths or missing_shards:
            label = str(
                (selected_profile or {}).get("label")
                or selected_model
                or "llama.cpp"
            )
            expected_primary = _llama_cpp_profile_expected_filename(selected_profile)
            error = (
                f"{label} のmodel_pathはprimary shard "
                f"{expected_primary!r} を指定してください。"
                if not shard_paths
                else (
                    f"{label} のGGUF shardが不足しています: "
                    f"{', '.join(missing_shards)}。"
                    "primary shardと同じdirectoryに配置してください。"
                )
            )
            return {
                "model": selected_model,
                "profile": profile,
                "settings": settings,
                "managed": True,
                "auto_start": True,
                "state": "model_path_not_found",
                "model_path": model_path,
                "model_path_source": path_source,
                "model_path_status": "not_found",
                "executable_status": "not_checked",
                "minimum_build": _llama_cpp_effective_minimum_build(profile),
                "error": error,
                **_llama_cpp_mtp_runtime_fields(settings),
            }

    if not managed:
        state = "external" if external or external_operator_router else "unmanaged"
        return {
            "model": selected_model,
            "profile": profile,
            "settings": settings,
            "managed": False,
            "auto_start": auto_start,
            "state": state,
            "model_path": model_path,
            "model_path_source": path_source,
            "model_path_status": "not_applicable",
            "executable_status": "not_applicable",
            "minimum_build": None,
            "error": None,
            **_llama_cpp_mtp_runtime_fields(settings),
        }

    if not auto_start:
        # FLASH_MTP_REVIEW_FIX_V3_MANUAL_FAIL_CLOSED
        # Artifact discovery proves only local files. For an
        # operator-owned/manual endpoint it does not prove that the
        # running server is the MTP-capable binary/commit.
        manual_settings = settings
        if bool(settings.get("mtp_enabled")) and bool(settings.get("mtp_available")):
            executable_text = str(settings.get("executable") or "").strip()
            cached_capability = (
                _llama_cpp_mtp_cli_cached(executable_text)
                if executable_text
                else None
            )
            manual_settings = dict(settings)
            manual_settings["mtp_available"] = False
            if cached_capability is False:
                manual_settings["mtp_status"] = "unsupported_build"
                manual_settings["mtp_reason"] = (
                    "手動起動llama-serverが--spec-type draft-mtpを提供しないことが"
                    "既知のため、MTPをready扱いしません。"
                )
            else:
                manual_settings["mtp_status"] = "runtime_unverified"
                manual_settings["mtp_reason"] = (
                    "auto_start=Falseの手動serverではartifact metadataだけでは"
                    "稼働中llama-serverのMTP/commit互換性を確認できないため、"
                    "MTPをready扱いしません。"
                )

        # Endpoint reachability remains owned by the existing manual
        # connection validator. This branch only fixes MTP truthfulness.
        return {
            "model": selected_model,
            "profile": profile,
            "settings": manual_settings,
            "managed": True,
            "auto_start": False,
            "state": "manual",
            "model_path": model_path,
            "model_path_source": path_source,
            "model_path_status": "configured" if model_path else "missing",
            "executable_status": "not_required",
            "minimum_build": _llama_cpp_effective_minimum_build(profile),
            "error": None,
            **_llama_cpp_mtp_runtime_fields(manual_settings),
        }

    path_profile_error = _llama_cpp_model_path_profile_mismatch_error(
        selected_model,
        selected_profile,
        model_path,
    )
    if path_profile_error:
        return {
            "model": selected_model,
            "profile": profile,
            "settings": settings,
            "managed": True,
            "auto_start": True,
            "state": "model_path_profile_mismatch",
            "model_path": model_path,
            "model_path_source": path_source,
            "model_path_status": "mismatch",
            "executable_status": "not_checked",
            "minimum_build": _llama_cpp_effective_minimum_build(profile),
            "error": path_profile_error,
            **_llama_cpp_mtp_runtime_fields(settings),
        }

    if not model_path:
        label = str((profile or {}).get("label") or selected_model or "llama.cpp")
        return {
            "model": selected_model,
            "profile": profile,
            "settings": settings,
            "managed": True,
            "auto_start": True,
            "state": "missing_model_path",
            "model_path": "",
            "model_path_source": "missing",
            "model_path_status": "missing",
            "executable_status": "not_checked",
            "minimum_build": _llama_cpp_effective_minimum_build(profile),
            "error": (
                f"{label} のGGUF model_pathが未設定です（model_path is not configured）。"
                "自動検出対象の保存先にGGUFを配置するか、"
                "openai_compatible_local.llama_cpp.model_pathを指定してください。"
            ),
            **_llama_cpp_mtp_runtime_fields(settings),
        }

    path = Path(model_path).expanduser()
    if not path.is_file():
        label = str((profile or {}).get("label") or selected_model or "llama.cpp")
        return {
            "model": selected_model,
            "profile": profile,
            "settings": settings,
            "managed": True,
            "auto_start": True,
            "state": "model_path_not_found",
            "model_path": model_path,
            "model_path_source": path_source,
            "model_path_status": "not_found",
            "executable_status": "not_checked",
            "minimum_build": _llama_cpp_effective_minimum_build(profile),
            "error": f"{label} のGGUF model_pathが存在しません（model_path does not exist）: {model_path}",
            **_llama_cpp_mtp_runtime_fields(settings),
        }

    try:
        executable = _resolve_llama_cpp_executable(
            str(settings.get("executable") or ""),
            is_windows=is_windows,
        )
    except Exception as exc:
        return {
            "model": selected_model,
            "profile": profile,
            "settings": settings,
            "managed": True,
            "auto_start": True,
            "state": "executable_not_found",
            "model_path": model_path,
            "model_path_source": path_source,
            "model_path_status": "ok",
            "executable_status": "not_found",
            "minimum_build": _llama_cpp_effective_minimum_build(profile),
            "error": str(exc),
            **_llama_cpp_mtp_runtime_fields(settings),
        }

    # Resolution is called from session turn construction and generation
    # hot paths.  Only project an already-known incompatibility here; the
    # first actual launch/preflight performs the one-time ``--help`` probe.
    settings = _llama_cpp_settings_with_mtp_cli_capability(
        settings,
        executable,
        probe=False,
    )

    return {
        "model": selected_model,
        "profile": profile,
        "settings": settings,
        "managed": True,
        "auto_start": True,
        "state": "ready",
        "model_path": model_path,
        "model_path_source": path_source,
        "model_path_status": "ok",
        "executable_status": "ok",
        "minimum_build": _llama_cpp_effective_minimum_build(profile),
        "error": None,
        **_llama_cpp_mtp_runtime_fields(settings),
    }


def _llama_cpp_effective_minimum_build(
    model_profile: dict[str, object] | None,
) -> int | None:
    """Return the profile's effective load/tool minimum from metadata."""

    if not model_profile:
        return None
    minimum = model_profile.get("minimum_llama_cpp_build")
    capability_minimum = model_profile.get("reasoning_tools_minimum_llama_cpp_build")
    capabilities = model_profile.get("capabilities")
    supports_reasoning = bool(
        capabilities.get("reasoning") if isinstance(capabilities, dict) else model_profile.get("supports_reasoning")
    )
    supports_tools = bool(
        capabilities.get("tools") if isinstance(capabilities, dict) else model_profile.get("supports_tools")
    )
    if supports_reasoning and supports_tools and capability_minimum is not None:
        try:
            capability_value = int(capability_minimum)
            minimum = max(int(minimum or 0), capability_value)
        except (TypeError, ValueError):
            pass
    try:
        return int(minimum) if minimum is not None else None
    except (TypeError, ValueError):
        return None


def llama_cpp_runtime_requirement(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> str | None:
    """Render the selected profile's minimum build from registry metadata."""

    resolved = resolve_llama_cpp_runtime(
        config,
        model=model,
        overrides=overrides,
        is_windows=is_windows,
    )
    minimum = resolved.get("minimum_build")
    profile = resolved.get("profile")
    if minimum is None:
        return None
    label = (
        str(profile.get("label") or resolved.get("model") or "llama.cpp")
        if isinstance(profile, dict)
        else str(resolved.get("model") or "llama.cpp")
    )
    return f"{label}にはllama.cpp b{minimum}以上が必要です。"


def _llama_cpp_managed_extra_flag(token: object) -> str | None:
    """Return the managed option name represented by one extra argv token."""

    text = str(token or "").strip()
    if not text.startswith("-"):
        return None
    name = text.split("=", 1)[0].casefold()
    return name if name in _LLAMA_CPP_MANAGED_EXTRA_FLAGS else None


def _validate_llama_cpp_extra_args(extra_args: object) -> None:
    """Reject runtime-owned llama.cpp flags from user-provided extras."""

    if isinstance(extra_args, str):
        try:
            tokens = shlex.split(extra_args, posix=not _IS_WINDOWS)
        except ValueError as exc:
            raise RuntimeError(f"llama.cpp extra_args が不正です: {exc}") from exc
    elif isinstance(extra_args, (list, tuple)):
        tokens = [str(item) for item in extra_args]
    else:
        tokens = []
    for token in tokens:
        managed = _llama_cpp_managed_extra_flag(token)
        if managed:
            raise RuntimeError(
                "llama.cpp extra_args では管理対象引数を指定できません: "
                f"{token!r}（{managed} は nested 設定で指定してください）"
            )


def _llama_cpp_is_muse_glimmer_selection(
    model: str | None,
    *,
    model_alias: str = "",
    model_path: str = "",
) -> bool:
    # Compatibility predicate retained for existing callers/tests.  New
    # model-specific behaviour is resolved from the profile registry.
    profile = llama_cpp_model_profile(
        model,
        model_path=model_path,
        served_alias=model_alias,
    )
    return llama_cpp_profile_legacy_kind(profile) == "muse-glimmer"


def _llama_cpp_declared_model_filenames(
    model_profile: dict[str, object] | None,
) -> list[str]:
    if not isinstance(model_profile, dict):
        return []
    primary = str(
        model_profile.get("gguf_filename")
        or model_profile.get("filename")
        or model_profile.get("model_filename")
        or ""
    ).strip()
    declared = model_profile.get("gguf_filenames")
    values = [primary, *(declared if isinstance(declared, (list, tuple)) else [])]
    filenames: list[str] = []
    for value in values:
        name = str(value or "").strip()
        if not name or name in {".", ".."} or name != Path(name).name or "\\" in name:
            return []
        if name not in filenames:
            filenames.append(name)
    return filenames


def _llama_cpp_model_path_shards(
    model_profile: dict[str, object] | None,
    primary_path: str | Path,
) -> list[Path]:
    filenames = _llama_cpp_declared_model_filenames(model_profile)
    if not filenames:
        return []
    primary = Path(primary_path).expanduser()
    declared = (model_profile or {}).get("gguf_filenames")
    if not isinstance(declared, (list, tuple)) or not declared:
        return [primary]
    if primary.name != filenames[0]:
        return []
    return [primary.parent / filename for filename in filenames]


def _discover_llama_cpp_model_path(
    model_profile: dict[str, object] | None,
    *,
    roots: list[Path] | None = None,
) -> str:
    """Best-effort GGUF discovery for registered llama.cpp profiles."""

    if not model_profile:
        return ""
    discovery_roots = list(roots or [])
    if (
        _DEFAULT_HOT_LLM_ROOT != default_llama_cpp_model_root()
        and _DEFAULT_HOT_LLM_ROOT not in discovery_roots
    ):
        discovery_roots.insert(0, _DEFAULT_HOT_LLM_ROOT)
    if not discovery_roots:
        discovery_roots = [default_llama_cpp_model_root()]
    filenames = _llama_cpp_declared_model_filenames(model_profile)
    official = filenames[0] if filenames else ""
    if not official and any(
        model_profile.get(key)
        for key in ("gguf_filename", "filename", "model_filename", "gguf_filenames")
    ):
        return ""
    for root in discovery_roots:
        if not root.is_dir():
            continue
        if official:
            for candidate in root.rglob(official):
                # ``rglob`` can encounter a symlink/junction below an
                # otherwise trusted model root.  Resolve every discovered
                # shard through the shared containment check before using it
                # for status or launch; never follow an escape outside the
                # configured root.
                try:
                    safe_candidate = validate_managed_child(
                        root,
                        candidate,
                        kind="model",
                    )
                    shards = _llama_cpp_model_path_shards(
                        model_profile,
                        safe_candidate,
                    )
                    safe_shards = [
                        validate_managed_child(root, path, kind="model")
                        for path in shards
                    ]
                except ValueError:
                    continue
                if (
                    safe_candidate.is_file()
                    and safe_shards
                    and all(path.is_file() for path in safe_shards)
                ):
                    return str(safe_candidate)

    # Registered non-Glimmer profiles declare an exact GGUF filename.  Never
    # silently pick an arbitrary newest file from their profile directory:
    # that can load a different model while the served alias still appears
    # superficially valid.  Muse Glimmer retains its historical directory fallback
    # because its published k-quant artifact has no one canonical filename.
    if official and llama_cpp_profile_legacy_kind(model_profile) != "muse-glimmer":
        return ""

    search_dirs: list[Path] = []
    for root in discovery_roots:
        if llama_cpp_profile_legacy_kind(model_profile) == "muse-glimmer":
            search_dirs.extend(
                [
                    root / "Muse-Glimmer-30B",
                    root / "muse-glimmer-30b",
                ]
            )
        profile_id = str(model_profile.get("id") or "").strip()
        if profile_id:
            search_dirs.append(root / profile_id)
    for directory in search_dirs:
        if not directory.is_dir():
            continue
        ggufs = sorted(
            directory.glob("*.gguf"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        for candidate in ggufs:
            try:
                safe_candidate = validate_managed_child(
                    directory,
                    candidate,
                    kind="model",
                )
            except ValueError:
                continue
            if safe_candidate.is_file():
                return str(safe_candidate)
    return ""


def _discover_llama_cpp_mtp_artifact_path(
    model_profile: dict[str, object] | None,
    *,
    base_model_path: str = "",
    discovery_roots: list[Path] | None = None,
) -> str:
    """Discover only companion filenames declared by profile metadata.

    The existing managed-model root is reused, but unlike base GGUF
    discovery this function never chooses an arbitrary ``*.gguf``.  That is
    important for Qwen3.8 Heretic: its profile intentionally declares no
    compatible companion and therefore cannot accidentally pair with the
    official Qwen MTP weights.
    """

    metadata = llama_cpp_mtp_metadata(profile=model_profile)
    if not metadata or not bool(metadata.get("supported")):
        return ""
    filenames = [
        str(filename).strip()
        for filename in metadata.get("companion_filenames", [])
        if str(filename).strip()
    ]
    if not filenames:
        return ""

    search_dirs: list[Path] = []
    roots = list(discovery_roots or [])
    if _DEFAULT_HOT_LLM_ROOT != default_llama_cpp_model_root() and _DEFAULT_HOT_LLM_ROOT not in roots:
        roots.insert(0, _DEFAULT_HOT_LLM_ROOT)
    if not roots:
        roots = [default_llama_cpp_model_root()]
    base_path = Path(str(base_model_path or "")).expanduser()
    if base_path.is_file() and base_path.parent not in search_dirs:
        search_dirs.append(base_path.parent)
    profile_id = str((model_profile or {}).get("id") or "").strip()
    for root in roots:
        if root.is_dir() and root not in search_dirs:
            search_dirs.append(root)
        if profile_id:
            profile_dir = root / profile_id
            if profile_dir not in search_dirs:
                search_dirs.append(profile_dir)

    for filename in filenames:
        for directory in search_dirs:
            if not directory.is_dir():
                continue
            # Exact metadata-declared filenames only; no wildcard or newest
            # arbitrary GGUF fallback is permitted for MTP companions.
            try:
                matches = directory.rglob(filename)
            except OSError:
                continue
            for candidate in matches:
                if candidate.name != filename:
                    continue
                safe_candidate: Path | None = None
                # A search directory may originate from an explicit model
                # path outside the configured root, so only apply root
                # containment when this candidate is under one of the
                # resolver-provided discovery roots.  Explicit paths still
                # require a regular, non-symlink file below.
                for root in roots:
                    try:
                        safe_candidate = validate_managed_child(
                            root,
                            candidate,
                            kind="model",
                        )
                        break
                    except ValueError:
                        continue
                candidate_to_use = safe_candidate or candidate
                if (
                    candidate_to_use.parent.is_symlink()
                    or not _llama_cpp_regular_non_symlink_file(candidate_to_use)
                ):
                    continue
                try:
                    return str(candidate_to_use.resolve(strict=True))
                except (OSError, RuntimeError):
                    return str(candidate_to_use.absolute())
    return ""


def _llama_cpp_mtp_search_directories(
    model_profile: dict[str, object] | None,
    *,
    base_model_path: str = "",
    discovery_roots: list[Path] | None = None,
) -> list[Path]:
    """Return ordered directories for exact embedded-variant discovery.

    The selected base directory wins, followed by the canonical hot root, the
    same configured roots used for ordinary profile discovery, and each
    profile-specific directory.  No caller-provided MTP path is accepted and
    no arbitrary GGUF filename is ever selected by this helper.
    """

    directories: list[Path] = []
    seen: set[str] = set()

    def add(value: object) -> None:
        text = str(value or "").strip()
        if not text:
            return
        try:
            directory = Path(text).expanduser()
        except (OSError, RuntimeError, ValueError):
            return
        key = os.path.normcase(os.path.normpath(str(directory)))
        if key in seen:
            return
        seen.add(key)
        directories.append(directory)

    base = Path(str(base_model_path or "")).expanduser()
    if base.is_file():
        add(base.parent)

    # Keep the documented precedence stable: the canonical hot root is
    # checked before configurable/profile-inferred roots.  ``discovery_roots``
    # may already contain the hot root (and the per-user fallback below), so
    # the normal de-duplication in ``add`` preserves a single deterministic
    # entry while still allowing explicit roots to follow it.
    roots = list(discovery_roots or [])
    if _DEFAULT_HOT_LLM_ROOT != default_llama_cpp_model_root() and _DEFAULT_HOT_LLM_ROOT not in roots:
        roots.insert(0, _DEFAULT_HOT_LLM_ROOT)
    if not roots:
        roots = [default_llama_cpp_model_root()]
    profile_id = str((model_profile or {}).get("id") or "").strip()
    for root in roots:
        add(root)
    if profile_id:
        for root in roots:
            add(Path(root) / profile_id)
    return directories


def _llama_cpp_regular_non_symlink_file(path: Path) -> bool:
    """Return True only for a regular file owned by the model directory."""

    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def _llama_cpp_mtp_directory_signatures(
    directories: list[Path],
) -> tuple[tuple[object, ...], ...]:
    """Return cheap directory signatures for short-lived negative caching."""

    signatures: list[tuple[object, ...]] = []
    for directory in directories:
        try:
            stat_result = directory.stat()
            signatures.append(
                (
                    os.path.normcase(os.path.normpath(str(directory))),
                    int(getattr(stat_result, "st_mtime_ns", 0)),
                    int(getattr(stat_result, "st_size", 0)),
                )
            )
        except OSError:
            signatures.append(
                (os.path.normcase(os.path.normpath(str(directory))), None, None)
            )
    return tuple(signatures)


def _resolve_llama_cpp_mtp_embedded_variant(
    model_profile: dict[str, object] | None,
    *,
    base_model_path: str = "",
    discovery_roots: list[Path] | None = None,
) -> tuple[str, list[str]]:
    """Resolve a complete exact embedded variant, returning missing names too."""

    metadata = llama_cpp_mtp_metadata(profile=model_profile)
    if (
        not metadata
        or not bool(metadata.get("supported"))
        or str(metadata.get("mode") or "") != "embedded"
    ):
        return "", []
    variant = metadata.get("embedded_variant")
    if not isinstance(variant, dict):
        return "", []
    primary = str(variant.get("primary_filename") or "").strip()
    raw_filenames = variant.get("filenames")
    if (
        not primary
        or not isinstance(raw_filenames, (list, tuple))
        or not raw_filenames
        or str(raw_filenames[0]) != primary
    ):
        return "", []
    filenames = [str(item).strip() for item in raw_filenames if str(item).strip()]
    if len(filenames) != len(raw_filenames) or len(set(filenames)) != len(filenames):
        return "", filenames

    search_directories = _llama_cpp_mtp_search_directories(
        model_profile,
        base_model_path=base_model_path,
        discovery_roots=discovery_roots,
    )
    cache_key = (
        str((model_profile or {}).get("id") or "").strip().casefold(),
        os.path.normcase(os.path.normpath(str(base_model_path or ""))),
        tuple(
            os.path.normcase(os.path.normpath(str(directory)))
            for directory in search_directories
        ),
        tuple(filenames),
    )
    directory_signatures = _llama_cpp_mtp_directory_signatures(search_directories)
    with _LLAMA_CPP_MTP_VARIANT_CACHE_LOCK:
        cached_path = _LLAMA_CPP_MTP_VARIANT_CACHE.get(cache_key, "")
    if cached_path:
        cached = Path(cached_path)
        try:
            cached_parent = cached.resolve(strict=True).parent
        except (OSError, RuntimeError):
            cached_parent = None
        cached_under_search_root = False
        if cached_parent is not None:
            for directory in search_directories:
                try:
                    cached_parent.relative_to(directory.resolve(strict=False))
                except (OSError, RuntimeError, ValueError):
                    continue
                cached_under_search_root = True
                break
        if (
            cached.name == primary
            and cached_under_search_root
            and all(
                _llama_cpp_regular_non_symlink_file(cached.parent / filename)
                for filename in filenames
            )
        ):
            # FLASH_MTP_REVIEW_FIX_V3_POSITIVE_CACHE_NONAUTHORITATIVE
            # Positive cache entries are hints only: a complete variant
            # can appear later in a higher-priority root. Fall through
            # to the existing deterministic root scan. The existing
            # signature-guarded negative cache remains unchanged.
            pass
        with _LLAMA_CPP_MTP_VARIANT_CACHE_LOCK:
            _LLAMA_CPP_MTP_VARIANT_CACHE.pop(cache_key, None)

    with _LLAMA_CPP_MTP_VARIANT_CACHE_LOCK:
        negative = _LLAMA_CPP_MTP_VARIANT_NEGATIVE_CACHE.get(cache_key)
    if (
        negative is not None
        and time.monotonic() - negative[0] < 2.0
        and negative[1] == directory_signatures
    ):
        return "", list(negative[2])

    missing: set[str] = set(filenames)
    root_candidates = [Path(root) for root in (discovery_roots or [])]

    def _strict_regular(path: Path) -> bool:
        """Reject symlink/reparse files when scanning an explicit directory."""

        if not _llama_cpp_regular_non_symlink_file(path):
            return False
        try:
            resolved = path.resolve(strict=True)
            absolute = path.absolute()
        except (OSError, RuntimeError):
            return False
        return os.path.normcase(os.path.normpath(str(resolved))) == os.path.normcase(
            os.path.normpath(str(absolute))
        )

    for directory in search_directories:
        if not directory.is_dir():
            continue
        candidates: list[Path] = [directory / primary]
        try:
            candidates.extend(
                sorted(
                    directory.rglob(primary),
                    key=lambda path: os.path.normcase(
                        os.path.normpath(str(path))
                    ),
                )
            )
        except OSError:
            continue
        seen_candidates: set[str] = set()
        for candidate in candidates:
            key = os.path.normcase(os.path.normpath(str(candidate)))
            if key in seen_candidates:
                continue
            seen_candidates.add(key)
            if candidate.name != primary:
                continue
            matched_root: Path | None = None
            safe_candidate: Path | None = None
            for root in root_candidates:
                try:
                    safe_candidate = validate_managed_child(
                        root,
                        candidate,
                        kind="model",
                    )
                    matched_root = root
                    break
                except ValueError:
                    continue
            candidate_to_use = safe_candidate or candidate
            if not _strict_regular(candidate_to_use):
                continue
            parent = candidate_to_use.parent
            if matched_root is not None:
                try:
                    shard_paths = [
                        validate_managed_child(
                            matched_root,
                            parent / filename,
                            kind="model",
                        )
                        for filename in filenames
                    ]
                except ValueError:
                    continue
            else:
                shard_paths = [parent / filename for filename in filenames]
            absent = [
                filename
                for filename, shard_path in zip(filenames, shard_paths)
                if not _strict_regular(shard_path)
            ]
            if not absent:
                try:
                    resolved = str(candidate_to_use.resolve(strict=True))
                except (OSError, RuntimeError):
                    resolved = str(candidate_to_use.absolute())
                with _LLAMA_CPP_MTP_VARIANT_CACHE_LOCK:
                    _LLAMA_CPP_MTP_VARIANT_CACHE[cache_key] = resolved
                    _LLAMA_CPP_MTP_VARIANT_NEGATIVE_CACHE.pop(cache_key, None)
                return resolved, []
            missing.update(absent)
    missing_result = tuple(filename for filename in filenames if filename in missing)
    with _LLAMA_CPP_MTP_VARIANT_CACHE_LOCK:
        _LLAMA_CPP_MTP_VARIANT_NEGATIVE_CACHE[cache_key] = (
            time.monotonic(),
            directory_signatures,
            missing_result,
        )
    return "", list(missing_result)


def _discover_llama_cpp_mtp_embedded_variant(
    model_profile: dict[str, object] | None,
    *,
    base_model_path: str = "",
    discovery_roots: list[Path] | None = None,
) -> str:
    """Discover the primary shard of a complete embedded MTP variant."""

    primary, _missing = _resolve_llama_cpp_mtp_embedded_variant(
        model_profile,
        base_model_path=base_model_path,
        discovery_roots=discovery_roots,
    )
    return primary


def _resolve_llama_cpp_mtp(
    model_profile: dict[str, object],
    *,
    enabled: bool,
    base_model_path: str = "",
    discovery_roots: list[Path] | None = None,
) -> dict[str, object]:
    """Resolve the read-only MTP availability projection for one profile."""

    metadata = llama_cpp_mtp_metadata(profile=model_profile) or {
        "supported": False,
        "default_enabled": False,
        "mode": "unavailable",
        "companion_filenames": [],
        "reason": "選択したllama.cpp profileにMTP metadataがありません。",
    }
    supported = bool(metadata.get("supported"))
    mode = str(metadata.get("mode") or "unavailable")
    base_reason = str(metadata.get("reason") or "").strip()
    if not supported:
        return {
            "supported": False,
            "available": False,
            "status": (
                "disabled"
                if not enabled
                else "compatibility_unverified"
                if mode == "unavailable"
                else "unavailable"
            ),
            "reason": (
                "MTPはOFFです。"
                if not enabled
                else base_reason or "選択したGGUFではMTPを利用できません。"
            ),
            "artifact_path": "",
            "variant_model_path": "",
            "mode": mode,
        }

    if mode == "embedded":
        # The Flash profile defaults to MTP OFF.  Do not recursively scan
        # configured model roots (which may contain terabytes of GGUFs) just
        # to populate a read-only path that cannot be used by this launch.
        if not enabled:
            return {
                "supported": True,
                "available": False,
                "status": "disabled",
                "reason": "MTPはOFFです。",
                "artifact_path": "",
                "variant_model_path": "",
                "mode": mode,
            }
        if bool(metadata.get("embedded_in_primary")):
            primary_path = Path(str(base_model_path or "")).expanduser()
            if not _llama_cpp_regular_non_symlink_file(primary_path):
                return {
                    "supported": True,
                    "available": False,
                    "status": "unavailable",
                    "reason": (
                        base_reason
                        or "MTP layersを内蔵したprimary GGUFを解決できません。"
                    ),
                    "artifact_path": "",
                    "variant_model_path": "",
                    "mode": mode,
                }
            return {
                "supported": True,
                "available": True,
                "status": "ready",
                "reason": (
                    base_reason
                    or "primary GGUFに内蔵されたMTP/NextNを利用できます。"
                ),
                "artifact_path": "",
                "variant_model_path": "",
                "mode": mode,
            }
        variant_path, missing = _resolve_llama_cpp_mtp_embedded_variant(
            model_profile,
            base_model_path=base_model_path,
            discovery_roots=discovery_roots,
        )
        if not variant_path:
            missing_text = ", ".join(missing) if missing else "宣言済み4-shard variant"
            reason = base_reason or "互換性のあるembedded MTP variantを解決できません。"
            reason = f"{reason} 不足または不正なartifact: {missing_text}"
            return {
                "supported": True,
                "available": False,
                "status": "disabled" if not enabled else "unavailable",
                "reason": "MTPはOFFです。" if not enabled else reason,
                "artifact_path": "",
                "variant_model_path": "",
                "mode": mode,
            }
        return {
            "supported": True,
            "available": True,
            "status": "disabled" if not enabled else "ready",
            "reason": (
                "MTPはOFFです。"
                if not enabled
                else base_reason or "埋め込みMTP/NextNを利用できます。"
            ),
            "artifact_path": "",
            "variant_model_path": variant_path,
            "mode": mode,
        }

    # Companion mode is deliberately explicit. Resolve only exact filenames
    # declared by profile metadata; never accept a free-form path or infer a
    # companion from a quantization/model-id substring.
    declared_filenames = {
        Path(str(item)).name
        for item in metadata.get("companion_filenames", [])
        if str(item).strip()
    }
    if not declared_filenames:
        return {
            "supported": True,
            "available": False,
            "status": "disabled" if not enabled else "unavailable",
            "reason": (
                "MTPはOFFです。"
                if not enabled
                else "互換性を確認したMTP artifact filenameが未宣言です。"
            ),
            "artifact_path": "",
            "variant_model_path": "",
            "mode": mode,
        }
    artifact_path = _discover_llama_cpp_mtp_artifact_path(
        model_profile,
        base_model_path=base_model_path,
        discovery_roots=discovery_roots,
    )
    if not artifact_path:
        filenames = ", ".join(
            str(item)
            for item in metadata.get("companion_filenames", [])
            if str(item).strip()
        )
        reason = base_reason or "互換性のあるMTP artifactを解決できません。"
        if filenames:
            reason = f"{reason} 宣言済み候補: {filenames}"
        return {
            "supported": True,
            "available": False,
            "status": "disabled" if not enabled else "unavailable",
            "reason": "MTPはOFFです。" if not enabled else reason,
            "artifact_path": "",
            "variant_model_path": "",
            "mode": mode,
        }
    return {
        "supported": True,
        "available": True,
        "status": "disabled" if not enabled else "ready",
        "reason": "MTPはOFFです。" if not enabled else "互換性のあるMTP artifactを利用できます。",
        "artifact_path": artifact_path,
        "variant_model_path": "",
        "mode": mode,
    }


def _llama_cpp_profile_for_selection(
    model: str | None,
    *,
    model_alias: str = "",
    model_path: str = "",
) -> dict[str, object] | None:
    """Resolve model-specific llama.cpp metadata without model-ID branches."""

    return llama_cpp_model_profile(
        model,
        model_path=model_path,
        served_alias=model_alias,
    )


def _llama_cpp_profile_expected_filename(
    model_profile: dict[str, object] | None,
) -> str:
    """Return the profile's declared GGUF filename, when one exists."""

    if not isinstance(model_profile, dict):
        return ""
    # ``gguf_filename`` is the current registry field.  Keep the aliases for
    # older/custom profile metadata so a missing contract remains permissive.
    for key in (
        "expected_gguf_filename",
        "expected_filename",
        "gguf_filename",
        "filename",
        "model_filename",
        "official_filename",
    ):
        value = str(model_profile.get(key) or "").strip()
        if value:
            return Path(value).name
    return ""


def _llama_cpp_filename_family_marker(filename: str) -> str:
    """Extract a conservative family/version marker from a model filename."""

    stem = Path(str(filename or "")).stem.casefold()
    match = re.search(r"([a-z][a-z0-9]*(?:[._-]\d+)+)", stem)
    if not match:
        return ""
    return re.sub(r"[-_]", ".", match.group(1))


def _llama_cpp_model_path_profile_mismatch_error(
    selected_model: str,
    model_profile: dict[str, object] | None,
    model_path: str,
) -> str | None:
    """Return an actionable mismatch error for a known profile/path pair.

    A known profile may still use a user-named/custom GGUF path, so an
    arbitrary filename is accepted.  We reject only an explicitly registered
    different profile or a filename with an unambiguous family/version marker
    (for example Qwen3.8 selected with a Qwen3.6 GGUF).  Unknown profiles and
    metadata without an expected filename retain their existing contract.
    """

    expected_filename = _llama_cpp_profile_expected_filename(model_profile)
    actual_filename = Path(str(model_path or "")).name
    if not expected_filename or not actual_filename:
        return None

    selected_profile_id = str(
        (model_profile or {}).get("id") or selected_model or ""
    ).strip().casefold()
    path_profile = llama_cpp_model_profile(model_path=actual_filename)
    path_profile_id = str((path_profile or {}).get("id") or "").strip().casefold()

    mismatch_reason = ""
    declared_shards = (model_profile or {}).get("gguf_filenames")
    if isinstance(declared_shards, (list, tuple)) and declared_shards:
        filenames = _llama_cpp_declared_model_filenames(model_profile)
        if not filenames:
            mismatch_reason = "profileのGGUF shard filename metadataが不正です"
        elif actual_filename != filenames[0]:
            mismatch_reason = (
                f"primary shard={filenames[0]!r} が必要です"
                f" (actual {actual_filename!r})"
            )
    if (
        not mismatch_reason
        and path_profile_id
        and selected_profile_id
        and path_profile_id != selected_profile_id
        # Sibling profiles may deliberately share one GGUF (for example a
        # plain profile and a runtime-variant profile of the same model).
        # When the actual file is exactly the selected profile's declared
        # filename, filename lookup resolving to the sibling is not a
        # mismatch.
        and actual_filename.casefold() != expected_filename.casefold()
    ):
        mismatch_reason = (
            f"path profile={path_profile_id!r}"
            f" ({str((path_profile or {}).get('label') or path_profile_id)})"
        )
    elif not mismatch_reason:
        expected_marker = _llama_cpp_filename_family_marker(expected_filename)
        actual_marker = _llama_cpp_filename_family_marker(actual_filename)
        if expected_marker and actual_marker and expected_marker != actual_marker:
            mismatch_reason = (
                f"model family marker={actual_marker!r}"
                f" (expected {expected_marker!r})"
            )

    if not mismatch_reason:
        return None
    label = str(
        (model_profile or {}).get("label") or selected_model or "llama.cpp"
    ).strip()
    return (
        f"{label} のmodel_pathが選択profileと一致しないGGUFです（profile mismatch）。"
        f" selected={selected_model!r}, expected filename={expected_filename!r},"
        f" model_path={actual_filename!r}; {mismatch_reason}。"
    )


def _validate_llama_cpp_model_path_profile(
    selected_model: str,
    model_profile: dict[str, object] | None,
    model_path: str,
) -> None:
    """Raise the canonical profile/path mismatch error used by launchers."""

    error = _llama_cpp_model_path_profile_mismatch_error(
        selected_model,
        model_profile,
        model_path,
    )
    if error:
        raise RuntimeError(error)


def _llama_cpp_is_profile_selection(
    model: str | None,
    *,
    model_alias: str = "",
    model_path: str = "",
) -> bool:
    return _llama_cpp_profile_for_selection(
        model,
        model_alias=model_alias,
        model_path=model_path,
    ) is not None


def _llama_cpp_is_managed_selection(
    config: object | None,
    selected_model: str,
    settings: dict[str, object],
    *,
    overrides: dict[str, object] | None = None,
) -> bool:
    """Whether this selection is explicitly owned by the llama.cpp runtime."""

    model_id = str(selected_model or "").strip()
    if not model_id or model_id.casefold() == "local-model":
        # Keep the historical generic local-model connection untouched.
        return False
    if _llama_cpp_is_profile_selection(
        model_id,
        model_alias=str(settings.get("model_alias") or ""),
        model_path=str(settings.get("model_path") or ""),
    ):
        return True
    alias = str(settings.get("model_alias") or "").strip()
    if alias and model_id.casefold() == alias.casefold():
        return True
    raw = _llama_cpp_raw_settings(config)
    override_keys = set(overrides or {})
    return bool(
        (str(settings.get("model_path") or "").strip() and (
            bool(str(raw.get("model_path") or "").strip())
            or "model_path" in override_keys
        ))
        or (
            alias
            and ("model_alias" in raw or "model_alias" in override_keys)
        )
    )


def _llama_cpp_runtime_applies_to_selection(
    config: object | None,
    selected_model: str,
    *,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> bool:
    """Avoid inheriting a prior Muse Glimmer runtime for an unrelated custom model."""

    model_id = str(selected_model or "").strip()
    deployment = resolve_llm_deployment(config)
    if (
        deployment is not None
        and deployment.backend == "external"
        and deployment.effective_provider == "openai_compatible_local"
    ):
        return False
    # ``local-model`` is the operator-managed external OpenAI-compatible
    # endpoint.  Never let stale nested llama.cpp settings make it managed.
    if model_id.casefold() == "local-model" or is_basalt_model(model_id):
        return False
    if overrides:
        return True
    if _llama_cpp_is_profile_selection(model_id):
        return True
    raw = _llama_cpp_raw_settings(config)
    previous_model = str(
        _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()
    if (
        _llama_cpp_is_profile_selection(
            previous_model,
            model_alias=str(raw.get("model_alias") or ""),
            model_path=str(raw.get("model_path") or ""),
        )
        and not _llama_cpp_is_profile_selection(model_id)
    ):
        # During a hot switch this is the old persisted Muse Glimmer selection.  Do
        # not apply its GGUF/alias to an unrelated custom target.
        return False
    persisted_alias = str(raw.get("model_alias") or "").strip()
    if persisted_alias and model_id.casefold() == persisted_alias.casefold():
        return True
    persisted_path = str(raw.get("model_path") or "").strip()
    if persisted_path and not _llama_cpp_is_profile_selection(
        model_id,
        model_alias=persisted_alias,
        model_path=persisted_path,
    ):
        # A non-Glimmer GGUF path is an explicit managed runtime even when the
        # selected model ID currently differs from its alias; validation must
        # reject that mismatch rather than silently use a custom endpoint.
        return True
    if (
        persisted_alias
        and "model_alias" in raw
    ):
        return True
    # Environment aliases are explicit runtime configuration too.
    env_alias = str(os.getenv("LLAMA_CPP_MODEL_ALIAS") or "").strip()
    return bool(
        env_alias
        and model_id.casefold() == env_alias.casefold()
        and model_id.casefold() != "local-model"
    )


def _validate_llama_cpp_model_alias(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> bool:
    """Validate the selected ID against the served alias for managed GGUFs."""

    selected_model = _llama_cpp_selected_model(config, model)
    settings = _llama_cpp_settings(
        config,
        model=selected_model,
        overrides=overrides,
        is_windows=is_windows,
    )
    managed = _llama_cpp_is_managed_selection(
        config,
        selected_model,
        settings,
        overrides=overrides,
    )
    if not managed:
        return False
    alias = str(settings.get("model_alias") or "").strip()
    model_profile = _llama_cpp_profile_for_selection(
        selected_model,
        model_alias=alias,
        model_path=str(settings.get("model_path") or ""),
    )
    if model_profile and alias != str(model_profile.get("served_alias") or ""):
        label = str(model_profile.get("label") or model_profile.get("id") or "モデル")
        raise RuntimeError(
            f"{label}のmodel_aliasは{model_profile.get('served_alias')}固定です。"
            f"指定値={alias!r}"
        )
    if selected_model.casefold() != alias.casefold():
        raise RuntimeError(
            "llama.cppのselected modelとmodel_aliasが一致しません。"
            f"selected={selected_model!r}, alias={alias!r}"
        )
    return True


def _llama_cpp_selected_model(config: object | None, model: str | None = None) -> str:
    """Resolve the persisted local-model identity, not the active provider.

    ``openai_compatible_local.model`` is kept after switching away from the
    local provider so a later switch back can reuse it.  Callers that launch
    llama-server must still require an active ``openai_compatible_local``
    selection; this helper alone is not a start decision.
    """

    return str(
        model
        or _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()


def _should_start_llama_cpp(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> bool:
    """Whether AoiTalk should auto-start a managed llama-server.

    Persisted ``openai_compatible_local.*`` settings, a registered profile, or
    a local GGUF are not enough.  The active ``llm_provider`` must currently
    be ``openai_compatible_local``, and the selected model must be a managed
    llama.cpp selection rather than ``local-model`` or another bundled local
    profile.
    """

    provider = str(_config_get(config, "llm_provider", "") or "").strip().lower()
    if provider != "openai_compatible_local":
        return False
    deployment = resolve_llm_deployment(config)
    if (
        deployment is not None
        and deployment.backend == "external"
        and deployment.effective_provider == "openai_compatible_local"
    ):
        return False
    selected_model = _llama_cpp_selected_model(config, model)
    explicit_profile = llama_cpp_model_profile(selected_model)
    if selected_model.casefold() == "local-model":
        return False
    profile = local_server_profile_for_model(selected_model)
    if profile:
        return False
    settings = _llama_cpp_settings(
        config,
        model=selected_model,
        overrides=overrides,
        is_windows=is_windows,
    )
    if not bool(settings["auto_start"]):
        return False
    alias = str(settings["model_alias"] or "").strip()
    model_path = str(settings["model_path"] or "").strip()
    # Unknown model IDs must not auto-start merely because a nested GGUF path
    # still points at a different registered profile.
    if explicit_profile is None:
        if llama_cpp_model_profile(model_path=model_path) is not None:
            return False
        if selected_model.casefold() != alias.casefold():
            return False
        return bool(model_path)
    # Registered profiles are always eligible; custom models must explicitly
    # use the configured alias to avoid hijacking a generic local server.
    if not _llama_cpp_is_profile_selection(
        selected_model,
        model_alias=alias,
        model_path=model_path,
    ) and selected_model.casefold() != alias.casefold():
        return False
    # No GGUF path means deferred/manual configuration, not an attempted
    # startup.  This keeps the default local-model path backwards compatible.
    return bool(str(settings["model_path"] or "").strip())


def llama_cpp_managed_launch_configured(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> bool:
    """True when AoiTalk can launch an owned llama-server for this selection."""

    resolved = resolve_llama_cpp_runtime(
        config,
        model=model,
        overrides=overrides,
        is_windows=is_windows,
    )
    return bool(resolved.get("managed")) and resolved.get("state") == "ready"


def llama_cpp_managed_launch_configuration_error(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> str | None:
    """Return an actionable error when managed auto-start cannot be configured."""

    resolved = resolve_llama_cpp_runtime(
        config,
        model=model,
        overrides=overrides,
        is_windows=is_windows,
    )
    if not resolved.get("managed") or not resolved.get("auto_start"):
        return None
    return str(resolved.get("error") or "").strip() or None


def llama_cpp_manual_managed_runtime(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> bool:
    """True when a managed llama.cpp profile uses an external/manual endpoint."""

    selected_model = _llama_cpp_selected_model(config, model)
    if not _llama_cpp_runtime_applies_to_selection(
        config,
        selected_model,
        overrides=overrides,
    ):
        return False
    settings = _llama_cpp_settings(
        config,
        model=selected_model,
        overrides=overrides,
        is_windows=is_windows,
    )
    return _llama_cpp_is_managed_selection(
        config,
        selected_model,
        settings,
        overrides=overrides,
    ) and not bool(settings.get("auto_start"))


# Explicit server-named aliases keep the generic runtime discoverable for
# callers that mirror the existing ``_should_start_llama_cpp_server`` API.
_should_start_llama_cpp_server = _should_start_llama_cpp
_llama_cpp_runtime_settings = _llama_cpp_settings


def _openai_compatible_local_model_id(config: object | None) -> str:
    return str(
        _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()


def _openai_compatible_local_model(config: object | None) -> str:
    return _openai_compatible_local_model_id(config).lower()


def _selected_openai_compatible_profile(config: object | None) -> dict[str, str] | None:
    provider = str(_config_get(config, "llm_provider", "") or "").strip().lower()
    if provider != "openai_compatible_local":
        return None
    return local_server_profile_for_model(_openai_compatible_local_model_id(config))


def _should_start_exo_server(config: object | None) -> bool:
    profile = _selected_openai_compatible_profile(config)
    if not profile or profile.get("server") != "exo":
        return False
    if not _config_bool(config, "openai_compatible_local.exo.auto_start", True):
        return False
    return is_macos()


def _should_start_mlx_lm_server(config: object | None) -> bool:
    profile = _selected_openai_compatible_profile(config)
    if not profile or profile.get("server") != "mlx-lm":
        return False
    if not _config_bool(config, "openai_compatible_local.mlx_lm.auto_start", True):
        return False
    return is_macos()


def _openai_compatible_local_base_url(config: object | None) -> str:
    return openai_compatible_local_base_url(
        config,
        model=_openai_compatible_local_model_id(config),
    )


def _env_or_default(env_name: str, default: str | Path) -> str:
    return str(os.getenv(env_name) or default)


def _parse_positive_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _require_existing_path(path: str | Path, label: str, setting_hint: str) -> str:
    value = str(path)
    if not value or not Path(value).exists():
        raise RuntimeError(f"{label} not found: {value}. Set {setting_hint}.")
    return value


def _require_existing_file(path: str | Path, label: str, setting_hint: str) -> str:
    value = str(path)
    if not value or not Path(value).is_file():
        raise RuntimeError(f"{label} not found: {value}. Set {setting_hint}.")
    return value


def _resolve_optional_executable(value: str, label: str, setting_hint: str) -> str:
    if Path(value).exists():
        return value
    if shutil.which(value):
        return value
    raise RuntimeError(f"{label} not found: {value}. Set {setting_hint}.")


def _split_launch_command(command: str, label: str) -> list[str]:
    try:
        args = shlex.split(command)
    except ValueError as exc:
        raise RuntimeError(f"{label} command is invalid: {exc}") from exc
    if not args:
        raise RuntimeError(f"{label} command is empty.")
    return args


def _configured_command(config: object | None, env_name: str, config_key: str) -> str:
    return str(os.getenv(env_name) or _config_get(config, config_key, "") or "").strip()


def _configured_path(config: object | None, env_name: str, config_key: str) -> str:
    return str(os.getenv(env_name) or _config_get(config, config_key, "") or "").strip()


def _base_url_host_port(base_url: str) -> tuple[str, int]:
    parsed = urlparse(normalize_openai_compatible_base_url(base_url))
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return host, port


def _freetoken_selected_model(
    config: object | None,
    model: str | None = None,
) -> str:
    return str(
        model
        or _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()


def _freetoken_raw_settings(
    config: object | None,
) -> dict[str, object]:
    raw = _config_get(config, "openai_compatible_local.freetoken", {})
    return dict(raw) if isinstance(raw, dict) else {}


def _freetoken_extra_args(
    raw: dict[str, object],
    *,
    is_windows: bool | None = None,
) -> list[str]:
    value: object = os.getenv("FREETOKEN_EXTRA_ARGS")
    if value is None:
        value = raw.get("extra_args", [])
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = shlex.split(
                value,
                posix=not bool(
                    is_windows if is_windows is not None else _IS_WINDOWS
                ),
            )
        except ValueError as exc:
            raise RuntimeError(f"FreeToken extra_args が不正です: {exc}") from exc
    if not isinstance(value, (list, tuple)):
        raise RuntimeError(
            "FreeToken extra_args は配列または文字列で指定してください"
        )
    return [str(item) for item in value if str(item).strip()]


def _freetoken_managed_extra_flag(token: object) -> str | None:
    text = str(token or "").strip()
    if not text.startswith("-"):
        return None
    name = text.split("=", 1)[0].casefold()
    return name if name in _FREETOKEN_MANAGED_EXTRA_FLAGS else None


def _validate_freetoken_extra_args(extra_args: object) -> None:
    if isinstance(extra_args, str):
        try:
            tokens = shlex.split(extra_args, posix=not _IS_WINDOWS)
        except ValueError as exc:
            raise RuntimeError(f"FreeToken extra_args が不正です: {exc}") from exc
    elif isinstance(extra_args, (list, tuple)):
        tokens = [str(item) for item in extra_args]
    else:
        tokens = []
    for token in tokens:
        managed = _freetoken_managed_extra_flag(token)
        if managed:
            raise RuntimeError(
                "FreeToken extra_args では管理対象引数を指定できません: "
                f"{token!r}（{managed} は runtime 設定で指定してください）"
            )


def _freetoken_settings(
    config: object | None,
    *,
    model: str | None = None,
    is_windows: bool | None = None,
) -> dict[str, object]:
    selected_model = _freetoken_selected_model(config, model)
    if managed_local_runtime_for_model(config, selected_model) != "freetoken":
        return {
            "model": selected_model,
            "model_alias": selected_model,
            "model_path": "",
            "executable": "",
            "host": FREETOKEN_DEFAULT_HOST,
            "port": FREETOKEN_DEFAULT_PORT,
            "auto_start": False,
            "readiness_timeout": FREETOKEN_DEFAULT_READINESS_TIMEOUT,
            "extra_args": [],
            "manager_status": "external",
            "manager_error": None,
        }

    profile = freetoken_model_profile(selected_model)
    if not profile:
        raise RuntimeError(
            f"FreeToken trusted profile が見つかりません: {selected_model!r}"
        )

    raw = _freetoken_raw_settings(config)
    manager = ManagedLocalRuntimeManager(
        config,
        platform_name=(
            "windows"
            if bool(is_windows if is_windows is not None else _IS_WINDOWS)
            else None
        ),
    )
    status = manager.status(selected_model, "freetoken")

    host = str(
        os.getenv("FREETOKEN_HOST")
        or raw.get("host")
        or FREETOKEN_DEFAULT_HOST
    ).strip()
    if not host:
        host = FREETOKEN_DEFAULT_HOST

    port_value: object = (
        os.getenv("FREETOKEN_PORT")
        if os.getenv("FREETOKEN_PORT") is not None
        else raw.get("port", FREETOKEN_DEFAULT_PORT)
    )
    try:
        port = int(str(port_value).strip())
    except (TypeError, ValueError):
        port = FREETOKEN_DEFAULT_PORT
    if not (1 <= port <= 65535):
        port = FREETOKEN_DEFAULT_PORT

    auto_start_value: object = (
        os.getenv("FREETOKEN_AUTO_START")
        if os.getenv("FREETOKEN_AUTO_START") is not None
        else raw.get("auto_start", True)
    )
    if isinstance(auto_start_value, bool):
        auto_start = auto_start_value
    else:
        auto_start = str(auto_start_value).strip().lower() not in {
            "0",
            "false",
            "no",
            "off",
        }

    timeout_value: object = (
        os.getenv("FREETOKEN_READINESS_TIMEOUT")
        if os.getenv("FREETOKEN_READINESS_TIMEOUT") is not None
        else raw.get(
            "readiness_timeout",
            raw.get(
                "readiness_timeout_seconds",
                FREETOKEN_DEFAULT_READINESS_TIMEOUT,
            ),
        )
    )
    try:
        readiness_timeout = float(str(timeout_value).strip())
    except (TypeError, ValueError):
        readiness_timeout = FREETOKEN_DEFAULT_READINESS_TIMEOUT
    if readiness_timeout <= 0:
        readiness_timeout = FREETOKEN_DEFAULT_READINESS_TIMEOUT

    extra_args = _freetoken_extra_args(raw, is_windows=is_windows)
    model_alias = str(profile.get("id") or selected_model).strip()

    # model_path/runtime_path are accepted only from the trusted preparation
    # manager.  No config/env/free-form model path is consumed here.
    return {
        "model": selected_model,
        "model_alias": model_alias,
        "model_path": str(status.get("model_path") or "").strip(),
        "executable": str(status.get("runtime_path") or "").strip(),
        "host": host,
        "port": port,
        "auto_start": auto_start,
        "readiness_timeout": readiness_timeout,
        "extra_args": extra_args,
        "manager_status": str(status.get("status") or ""),
        "manager_error": status.get("error"),
    }


def _freetoken_base_url(
    config: object | None,
    *,
    model: str | None = None,
    is_windows: bool | None = None,
) -> str:
    settings = _freetoken_settings(
        config,
        model=model,
        is_windows=is_windows,
    )
    host = str(settings["host"] or FREETOKEN_DEFAULT_HOST).strip()
    if host in {"0.0.0.0", "::", "[::]", "::0"}:
        host = "127.0.0.1"
    host_for_url = (
        host if ":" not in host or host.startswith("[") else f"[{host}]"
    )
    return normalize_openai_compatible_base_url(
        f"http://{host_for_url}:{int(settings['port'])}/v1"
    )


def resolve_freetoken_runtime(
    config: object | None,
    *,
    model: str | None = None,
    is_windows: bool | None = None,
) -> dict[str, object]:
    selected_model = _freetoken_selected_model(config, model)
    if managed_local_runtime_for_model(config, selected_model) != "freetoken":
        return {
            "model": selected_model,
            "managed": False,
            "auto_start": False,
            "state": "external",
            "settings": {},
            "error": None,
        }

    settings = _freetoken_settings(
        config,
        model=selected_model,
        is_windows=is_windows,
    )
    manager_status = str(settings.get("manager_status") or "")
    error = str(settings.get("manager_error") or "").strip() or None

    if manager_status in {"installer_required", "unsupported"}:
        state = manager_status
    elif not settings.get("executable"):
        state = "runtime_missing"
    elif not settings.get("model_path"):
        state = "model_missing"
    else:
        state = "ready"

    return {
        "model": selected_model,
        "profile": freetoken_model_profile(selected_model),
        "managed": True,
        "auto_start": bool(settings["auto_start"]),
        "state": state,
        "settings": settings,
        "error": error,
    }


def freetoken_managed_launch_configured(
    config: object | None,
    *,
    model: str | None = None,
    is_windows: bool | None = None,
) -> bool:
    resolved = resolve_freetoken_runtime(
        config,
        model=model,
        is_windows=is_windows,
    )
    return (
        bool(resolved.get("managed"))
        and bool(resolved.get("auto_start"))
        and resolved.get("state") == "ready"
    )


def freetoken_managed_launch_configuration_error(
    config: object | None,
    *,
    model: str | None = None,
    is_windows: bool | None = None,
) -> str | None:
    resolved = resolve_freetoken_runtime(
        config,
        model=model,
        is_windows=is_windows,
    )
    if not resolved.get("managed") or not resolved.get("auto_start"):
        return None
    if resolved.get("state") == "ready":
        return None
    error = str(resolved.get("error") or "").strip()
    if error:
        return error
    return (
        "FreeToken managed runtime is not ready: "
        f"{resolved.get('state') or 'unknown'}"
    )


def _should_start_freetoken(
    config: object | None,
    *,
    model: str | None = None,
    is_windows: bool | None = None,
) -> bool:
    provider = str(
        _config_get(config, "llm_provider", "") or ""
    ).strip().lower()
    if provider != "openai_compatible_local":
        return False
    return freetoken_managed_launch_configured(
        config,
        model=model,
        is_windows=is_windows,
    )


def _freetoken_launch_plan(
    config: object | None,
    *,
    project_root: Path | None = None,
    model: str | None = None,
    is_windows: bool | None = None,
) -> tuple[list[str], Path]:
    settings = _freetoken_settings(
        config,
        model=model,
        is_windows=is_windows,
    )
    _validate_freetoken_extra_args(settings["extra_args"])

    executable = str(settings["executable"] or "").strip()
    if not executable:
        raise RuntimeError(
            str(settings.get("manager_error") or "")
            or "FreeToken executable が解決できません"
        )

    model_path = str(settings["model_path"] or "").strip()
    model_dir = Path(model_path).expanduser()
    if not model_path or not model_dir.is_dir() or model_dir.is_symlink():
        raise RuntimeError(
            "FreeToken managed model directory が準備されていません。"
            "ManagedLocalRuntimeManagerでモデルをprepareしてください。"
        )

    args = [
        executable,
        "serve",
        "--model",
        str(model_dir),
        "--host",
        str(settings["host"]),
        "--port",
        str(settings["port"]),
    ]
    args.extend(str(item) for item in settings["extra_args"])
    return args, project_root or HOME_ROOT


def _freetoken_health_ready(base_url: str) -> bool:
    normalized = normalize_openai_compatible_base_url(base_url)
    health_url = f"{normalized[:-3]}/health"
    try:
        with urlopen(health_url, timeout=2.0) as response:
            status = int(getattr(response, "status", 200) or 200)
            return 200 <= status < 300
    except Exception:
        return False


def _freetoken_readiness_ready(
    base_url: str,
    expected_alias: str,
) -> bool:
    if not _freetoken_health_ready(base_url):
        return False
    served_ids = _local_openai_model_ids_exact(base_url)
    return bool(expected_alias and expected_alias in served_ids)


def _wait_for_freetoken_readiness(
    proc: object,
    config: object | None,
    *,
    model: str | None = None,
    is_windows: bool | None = None,
) -> None:
    settings = _freetoken_settings(
        config,
        model=model,
        is_windows=is_windows,
    )
    base_url = _freetoken_base_url(
        config,
        model=model,
        is_windows=is_windows,
    )
    expected_alias = str(settings["model_alias"] or "").strip()
    timeout_seconds = float(settings["readiness_timeout"])
    deadline = time.monotonic() + timeout_seconds

    while time.monotonic() < deadline:
        try:
            if proc.poll() is not None:
                raise RuntimeError(
                    "FreeTokenがreadiness完了前に終了しました。"
                    " logs/models/freetoken.logを確認してください。"
                )
        except AttributeError:
            pass

        health_ready = _freetoken_health_ready(base_url)
        if health_ready:
            served_ids = _local_openai_model_ids_exact(base_url)
            if expected_alias in served_ids:
                return
            if served_ids:
                raise RuntimeError(
                    "FreeTokenは起動しましたが、/v1/modelsのmodelが一致しません。"
                    f"期待={expected_alias!r}, 実際={sorted(served_ids)!r}。"
                )
        time.sleep(0.25)

    raise RuntimeError(
        "FreeToken readiness timeoutです。"
        f"{timeout_seconds:g}秒以内に/healthと/v1/modelsで"
        f"model {expected_alias!r}を確認できませんでした。"
    )


def _is_openai_compatible_local_server_running(base_url: str) -> bool:
    normalized_url = normalize_openai_compatible_base_url(base_url)
    if _local_openai_model_ids(normalized_url):
        return True
    host, port = _base_url_host_port(normalized_url)
    return _is_port_open(host, port, timeout_seconds=0.5)


def _profile_base_url_for_model(
    config: object | None,
    model: str | None = None,
    base_url: str | None = None,
    *,
    prefer_profile: bool = False,
) -> str:
    if base_url:
        return normalize_openai_compatible_base_url(base_url)
    selected_model = model or _openai_compatible_local_model_id(config)
    profile = local_server_profile_for_model(selected_model) if prefer_profile else None
    if profile:
        return normalize_openai_compatible_base_url(profile["base_url"])
    return openai_compatible_local_base_url(config, model=selected_model)


def _exo_launch_plan(
    config: object | None,
    project_root: Path,
) -> tuple[list[str], Path]:
    command = _configured_command(
        config,
        "EXO_COMMAND",
        "openai_compatible_local.exo.command",
    )
    root_value = _configured_path(
        config,
        "EXO_ROOT",
        "openai_compatible_local.exo.root",
    )
    cwd = Path(root_value).expanduser() if root_value else project_root
    if command:
        return _split_launch_command(command, "exo"), cwd

    exo_exe = shutil.which("exo")
    if exo_exe:
        return [exo_exe], cwd

    uv_exe = shutil.which("uv")
    if root_value and uv_exe:
        return [uv_exe, "run", "exo"], cwd

    raise RuntimeError(
        f"exo launcher not found for {EXO_BASE_URL}. Install exo on PATH or set "
        "EXO_COMMAND / openai_compatible_local.exo.command."
    )


def _mlx_lm_launch_plan(
    config: object | None,
    *,
    model: str | None = None,
    base_url: str | None = None,
) -> tuple[list[str], Path]:
    command = _configured_command(
        config,
        "MLX_LM_COMMAND",
        "openai_compatible_local.mlx_lm.command",
    )
    project_root = HOME_ROOT
    if command:
        return _split_launch_command(command, "MLX LM"), project_root

    model_id = str(model or _openai_compatible_local_model_id(config)).strip()
    if not model_id:
        raise RuntimeError("MLX LM model is not configured.")

    resolved_base_url = _profile_base_url_for_model(config, model_id, base_url)
    host, port = _base_url_host_port(resolved_base_url)
    mlx_lm_server = shutil.which("mlx_lm.server")
    if mlx_lm_server:
        args = [mlx_lm_server]
    elif importlib.util.find_spec("mlx_lm") is not None:
        args = [sys.executable, "-m", "mlx_lm.server"]
    else:
        raise RuntimeError(
            f"MLX LM server not found for {MLX_LM_BASE_URL}. Install mlx-lm "
            "or set MLX_LM_COMMAND / openai_compatible_local.mlx_lm.command."
        )

    args.extend(["--model", model_id, "--port", str(port)])
    if host not in {"127.0.0.1", "localhost", "::1"}:
        args.extend(["--host", host])
    return args, project_root


def _local_openai_model_ids(base_url: str = "http://127.0.0.1:8080/v1") -> set[str]:
    try:
        normalized_base_url = normalize_openai_compatible_base_url(base_url)
        with urlopen(f"{normalized_base_url}/models", timeout=2.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return set()

    model_ids: set[str] = set()
    for item in payload.get("data", []):
        if isinstance(item, dict) and item.get("id"):
            model_ids.add(str(item["id"]).strip().lower())
    return model_ids


def _local_openai_model_ids_exact(base_url: str) -> set[str]:
    """Return served model IDs preserving case for alias equality checks."""

    try:
        normalized_base_url = normalize_openai_compatible_base_url(base_url)
        with urlopen(f"{normalized_base_url}/models", timeout=2.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return set()

    model_ids: set[str] = set()
    data = payload.get("data", []) if isinstance(payload, dict) else []
    for item in data:
        if isinstance(item, dict) and item.get("id"):
            model_ids.add(str(item["id"]).strip())
    return model_ids


# Descriptive alias used by the llama.cpp orchestration facade.
_llama_cpp_model_ids_exact = _local_openai_model_ids_exact


def _llama_cpp_base_url(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> str:
    settings = _llama_cpp_settings(
        config,
        model=model,
        overrides=overrides,
        is_windows=is_windows,
    )
    host = str(settings["host"] or LLAMA_CPP_DEFAULT_HOST).strip()
    if host in {"0.0.0.0", "::", "[::]", "::0"}:
        host = "127.0.0.1"
    host_for_url = host if ":" not in host or host.startswith("[") else f"[{host}]"
    port = int(settings["port"])
    return normalize_openai_compatible_base_url(f"http://{host_for_url}:{port}/v1")


def _resolve_llama_cpp_executable(
    configured: str,
    *,
    is_windows: bool | None = None,
) -> str:
    value = str(configured or "").strip()
    if value:
        path = Path(value).expanduser()
        if path.is_file():
            return str(path)
        resolved = shutil.which(value)
        if resolved:
            return resolved
        raise RuntimeError(
            f"llama-server executable not found: {value}. "
            "Set openai_compatible_local.llama_cpp.executable or LLAMA_CPP_EXECUTABLE."
        )

    windows = bool(is_windows if is_windows is not None else _IS_WINDOWS)
    executable_name = "llama-server.exe" if windows else "llama-server"
    resolved = shutil.which(executable_name)
    if resolved:
        return resolved
    raise RuntimeError(
        f"{executable_name} not found on PATH. "
        "Set openai_compatible_local.llama_cpp.executable or LLAMA_CPP_EXECUTABLE."
    )


def _validate_llama_cpp_version(
    executable: str,
    *,
    muse_glimmer: bool = False,
    minimum_build: int | None = None,
    model_label: str = "llama.cpp",
    required_commit: str | None = None,
) -> str | None:
    """Reject failed version probes and unverified profile build/commit requirements."""

    if minimum_build is None and muse_glimmer:
        minimum_build = _LLAMA_CPP_MIN_MUSE_GLIMMER_BUILD
    required_commit_text = str(required_commit or "").strip().lower()
    if required_commit_text and not re.fullmatch(
        r"[0-9a-f]{7,40}",
        required_commit_text,
    ):
        raise RuntimeError(
            f"{model_label} のrequired_llama_cpp_commitが不正です: {required_commit!r}"
        )
    if minimum_build is None and not required_commit_text:
        return None
    try:
        result = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        output = f"{result.stdout or ''}\n{result.stderr or ''}".strip()
    except Exception as exc:  # pragma: no cover - platform executable failure
        if required_commit_text:
            raise RuntimeError(
                f"{model_label}向けllama.cppのcommitを確認できませんでした。"
                f"required commit={required_commit_text} のllama-serverを使用してください。"
            ) from exc
        requirement = f"b{minimum_build}以上"
        raise RuntimeError(
            f"{model_label}向けllama.cppのバージョンを確認できませんでした。"
            f"{requirement}のllama-serverを用意してください。"
        ) from exc

    if getattr(result, "returncode", 0) != 0:
        raise RuntimeError(
            f"{model_label}向けllama-server --versionが失敗しました"
            f"（exit={result.returncode}、executable={executable}）。"
            "出力にbuild番号があっても起動を拒否します。"
        )

    if required_commit_text:
        commit_match = re.search(
            r"\bcommit\s*[:=]?\s*([0-9a-f]{7,40})\b",
            output,
            re.IGNORECASE,
        )
        if not commit_match:
            raise RuntimeError(
                f"{model_label}向けllama.cppのcommitをversion outputから確認できないため"
                "起動を拒否しました。"
                f"required commit={required_commit_text}。"
            )
        actual_commit = commit_match.group(1).lower()
        if not (
            actual_commit.startswith(required_commit_text)
            or required_commit_text.startswith(actual_commit)
        ):
            raise RuntimeError(
                f"{model_label}にはllama.cpp commit {required_commit_text} が必要です。"
                f"検出されたcommitは{actual_commit}です。"
            )

    if minimum_build is None:
        return output

    match = re.search(r"\bb(\d{4,6})\b", output, re.IGNORECASE)
    if not match:
        # Some packaged binaries print ``version: 9113`` without the usual
        # ``b`` prefix.  Treat that numeric build as authoritative as well.
        match = re.search(r"\bversion\s*[:=]?\s*(\d{4,6})\b", output, re.IGNORECASE)
    if not match:
        # Current official Windows release binaries identify the build in the
        # form ``version: 0.1.0-dev (build 10405, commit <sha>)``.  Keep the
        # marker explicit so a commit hash (or another unrelated number) is
        # never mistaken for a llama.cpp build ID.
        match = re.search(r"\bbuild\s*[:=]?\s*(\d{4,6})\b", output, re.IGNORECASE)
    if not match:
        requirement = f"b{minimum_build}以上"
        raise RuntimeError(
            f"{model_label}向けllama.cppのbuild番号を解析できないため起動を拒否しました。"
            f"{requirement}のllama-serverを使用してください。"
        )
    build = int(match.group(1))
    if build < minimum_build:
        effective_label = (
            "Muse Glimmer"
            if muse_glimmer and model_label == "llama.cpp"
            else model_label
        )
        raise RuntimeError(
            f"{effective_label}にはllama.cpp b{minimum_build}以上が必要です。"
            f"検出されたbuildはb{build}です。llama-serverを更新してください。"
        )
    return output


def _resolve_llama_cpp_profile_launch_executable(
    config: object | None,
    *,
    selected_model: str,
    settings: dict[str, object],
    model_profile: dict[str, object] | None,
    is_windows: bool | None = None,
) -> str:
    """Resolve and validate llama-server, recovering stale persisted paths.

    A persisted executable may outlive a managed runtime update and fail the
    selected profile's minimum build/commit contract.  In that narrow case,
    use the manager-owned current runtime when it validates for the same
    profile.  Explicit environment overrides and unregistered/custom models
    remain fail-closed so operators do not silently switch binaries.
    """

    configured, executable_source = llama_cpp_executable_setting(settings.get("executable"))
    minimum_build = _llama_cpp_effective_minimum_build(model_profile)
    managed_runtime_manager = None
    if model_profile and executable_source != "environment":
        managed_runtime_manager = ManagedLocalRuntimeManager(config)
    required_commit = ""
    if model_profile:
        if managed_runtime_manager is None:
            # An explicit executable still has to satisfy the selected
            # distribution (e.g. PrismML PQ2_0), not merely its build floor.
            required_commit = str(llama_cpp_required_commit(dict(model_profile)) or "")
        if managed_runtime_manager is not None:
            required_commit_resolver = getattr(
                managed_runtime_manager,
                "_llama_cpp_required_commit",
                None,
            )
            if callable(required_commit_resolver):
                required_commit = str(
                    required_commit_resolver(dict(model_profile)) or ""
                ).strip()
            else:
                # Compatibility for narrow test doubles and older embedders.
                required_commit = str(
                    model_profile.get("required_llama_cpp_commit") or ""
                ).strip()
    model_label = (
        str(model_profile.get("label") or selected_model)
        if model_profile
        else selected_model
    )

    def validate(executable: str) -> None:
        try:
            _validate_llama_cpp_version(
                executable,
                muse_glimmer=False,
                minimum_build=(
                    int(minimum_build) if minimum_build is not None else None
                ),
                model_label=model_label,
                required_commit=required_commit or None,
            )
        except RuntimeError as exc:
            raise RuntimeError(f"{exc} executable={executable}") from exc

    executable = ""
    try:
        executable = _resolve_llama_cpp_executable(
            configured,
            is_windows=is_windows,
        )
        validate(executable)
        return executable
    except RuntimeError:
        # Environment variables are explicit operator choices and must never
        # be shadowed by an automatically selected managed binary.
        if (
            executable_source == "environment"
            or not configured
            or model_profile is None
        ):
            raise

        if managed_runtime_manager is None:
            managed_runtime_manager = ManagedLocalRuntimeManager(config)
        recovered = recover_llama_cpp_profile_executable(
            managed_runtime_manager, configured, model_profile,
            source=executable_source, executable=executable,
        )
        fallback = recovered["executable"]
        if not fallback:
            raise
        if recovered["recovery"] == "legacy":
            logger.warning(
                "Persisted llama.cpp executable is incompatible with profile %s; "
                "using marker-backed legacy managed runtime %s; "
                "persisted config unchanged",
                selected_model,
                fallback,
            )
        else:
            logger.warning(
                "Persisted llama.cpp executable is incompatible with profile %s; "
                "using compatible managed runtime %s",
                selected_model,
                fallback,
            )
        return fallback


_LLAMA_CPP_CAPABILITY_CACHE: dict[tuple[object, ...], tuple[str, ...]] = {}
_LLAMA_CPP_CAPABILITY_CACHE_LOCK = threading.Lock()


def _llama_cpp_missing_capabilities(
    executable: str, required: list[str]
) -> list[str]:
    """Return required CLI tokens missing from ``llama-server --help``.

    Fail closed: when the executable cannot be probed at all, every required
    token is reported missing so launch stops with a clear capability error
    instead of an opaque llama.cpp argument failure (or, worse, a launch
    without the profile's control vector).
    """

    if not required:
        return []
    identity = _llama_cpp_executable_identity(executable)
    cache_key = (identity, tuple(required)) if identity is not None else None
    if cache_key is not None:
        with _LLAMA_CPP_CAPABILITY_CACHE_LOCK:
            cached = _LLAMA_CPP_CAPABILITY_CACHE.get(cache_key)
        if cached is not None:
            return list(cached)
    try:
        result = subprocess.run(
            [executable, "--help"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        output = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        output = ""
    missing = [token for token in required if token not in output]
    if cache_key is not None and output.strip():
        with _LLAMA_CPP_CAPABILITY_CACHE_LOCK:
            _LLAMA_CPP_CAPABILITY_CACHE[cache_key] = tuple(missing)
    return missing


def _llama_cpp_required_sidecar_path(
    *,
    settings: dict[str, object],
    model_file_path: Path,
    artifact: dict[str, object],
    label: str,
    selected_model: str,
) -> str:
    """Resolve one required sidecar beside the model, or fail closed."""

    filename = str(artifact.get("filename") or "")
    candidate = model_file_path.parent / filename
    if not _llama_cpp_regular_non_symlink_file(candidate):
        raise RuntimeError(
            f"{label} のrequired {artifact.get('kind') or 'artifact'}が"
            f"見つかりません: {filename}。"
            "未インストールとして扱い、素のモデルでは起動しません。"
            "設定タブからモデル一式をインストールしてください。"
        )
    if settings["model_root_source"] == "profile":
        candidate = validate_managed_child(settings["model_root"], candidate)
    return str(candidate)


def _llama_cpp_launch_plan(
    config: object | None,
    *,
    project_root: Path | None = None,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> tuple[list[str], Path]:
    settings = _llama_cpp_settings(
        config,
        model=model,
        overrides=overrides,
        is_windows=is_windows,
    )
    _validate_llama_cpp_extra_args(settings["extra_args"])
    selected_model = _llama_cpp_selected_model(config, model)
    model_path = str(settings["model_path"] or "").strip()
    if not model_path:
        raise RuntimeError(
            "llama.cpp GGUF model_path is not configured. Set "
            "openai_compatible_local.llama_cpp.model_path or LLAMA_CPP_MODEL_PATH."
        )
    model_file = _require_existing_file(
        model_path,
        "llama.cpp GGUF",
        "openai_compatible_local.llama_cpp.model_path",
    )
    model_file_path = Path(model_file)
    selected_profile = llama_cpp_model_profile(selected_model)
    _validate_llama_cpp_model_path_profile(
        selected_model,
        selected_profile,
        model_file,
    )
    declared_shards = (
        selected_profile.get("gguf_filenames")
        if isinstance(selected_profile, dict)
        else None
    )
    if isinstance(declared_shards, (list, tuple)) and declared_shards:
        shard_files = _llama_cpp_model_path_shards(selected_profile, model_file)
        if not shard_files:
            expected_primary = _llama_cpp_profile_expected_filename(selected_profile)
            raise RuntimeError(
                f"{str(selected_profile.get('label') or selected_model)} のmodel_pathは"
                f"primary shard {expected_primary!r} を指定してください。"
            )
        missing_shards = [path.name for path in shard_files if not path.is_file()]
        if missing_shards:
            raise RuntimeError(
                f"{str(selected_profile.get('label') or selected_model)} のGGUF shardが"
                f"不足しています: {', '.join(missing_shards)}。"
                "primary shardと同じdirectoryに配置してください。"
            )
    _validate_llama_cpp_model_alias(
        config,
        model=selected_model,
        overrides=overrides,
        is_windows=is_windows,
    )
    model_profile = _llama_cpp_profile_for_selection(
        selected_model,
        model_alias=str(settings["model_alias"] or ""),
        model_path=model_file,
    )
    mmproj_metadata = llama_cpp_mmproj_metadata(profile=model_profile)
    mmproj_path = ""
    if mmproj_metadata:
        candidate_mmproj = model_file_path.parent / str(mmproj_metadata["filename"])
        if _llama_cpp_regular_non_symlink_file(candidate_mmproj):
            if settings["model_root_source"] == "profile":
                candidate_mmproj = validate_managed_child(settings["model_root"], candidate_mmproj)
            mmproj_path = str(candidate_mmproj)
        elif mmproj_metadata.get("required"):
            raise RuntimeError(
                f"{str(model_profile.get('label') or selected_model)} のrequired mmprojが"
                f"見つかりません: {mmproj_metadata['filename']}"
            )
    executable = _resolve_llama_cpp_profile_launch_executable(
        config,
        selected_model=selected_model,
        settings=settings,
        model_profile=model_profile,
        is_windows=is_windows,
    )
    # Profile-owned speculative draft / control vector.  Both artifacts are
    # required: a missing file or an incapable llama.cpp build stops launch
    # here, before any process starts, with the exact missing piece named.
    profile_label = str(
        (model_profile or {}).get("label") or selected_model
    )
    speculative = llama_cpp_speculative_metadata(profile=model_profile)
    draft_path = ""
    if speculative:
        draft_path = _llama_cpp_required_sidecar_path(
            settings=settings,
            model_file_path=model_file_path,
            artifact=speculative["draft_artifact"],
            label=profile_label,
            selected_model=selected_model,
        )
    control_vector = llama_cpp_control_vector_metadata(profile=model_profile)
    control_vector_path = ""
    if control_vector:
        control_vector_path = _llama_cpp_required_sidecar_path(
            settings=settings,
            model_file_path=model_file_path,
            artifact=control_vector["artifact"],
            label=profile_label,
            selected_model=selected_model,
        )
    required_capabilities = llama_cpp_required_capabilities(
        profile=model_profile
    )
    if required_capabilities:
        missing_capabilities = _llama_cpp_missing_capabilities(
            executable, required_capabilities
        )
        if missing_capabilities:
            raise RuntimeError(
                f"{profile_label} には llama.cpp の "
                f"{', '.join(missing_capabilities)} 対応ビルドが必要です"
                f"（現在の実行ファイル: {executable}）。"
                "--cvec-mode project は上流llama.cpp公式releaseに未収録のため、"
                "対応ビルドへ更新するまで起動しません。"
            )

    args = [
        executable,
        "--model",
        model_file,
        "--alias",
        str(settings["model_alias"]),
        "--host",
        str(settings["host"]),
        "--port",
        str(settings["port"]),
        "--ctx-size",
        str(settings["context_size"]),
        "--n-gpu-layers",
        str(settings["gpu_layers"]),
    ]
    if mmproj_path:
        args.extend(["--mmproj", mmproj_path])
    extra_args = [str(item) for item in settings["extra_args"]]
    default_parallel = settings.get("default_parallel")
    if default_parallel not in (None, ""):
        has_parallel_arg = any(
            token.split("=", 1)[0].casefold() in {"--parallel", "-np"}
            for token in extra_args
        )
        if not has_parallel_arg:
            extra_args.extend(["--parallel", str(default_parallel)])
    if llama_cpp_thinking_mode(profile=model_profile) == "always":
        # LFM2.5's official template always emits a thinking section.  A
        # stale operator extra such as ``--reasoning off`` must not silently
        # change the parser contract; discard that one runtime switch and
        # apply the profile-owned ``on`` value below.
        filtered_extra_args: list[str] = []
        index = 0
        while index < len(extra_args):
            token = extra_args[index]
            option = token.split("=", 1)[0].casefold()
            if option in {"--reasoning", "-rea"}:
                index += 2 if "=" not in token and index + 1 < len(extra_args) else 1
                continue
            filtered_extra_args.append(token)
            index += 1
        extra_args = filtered_extra_args
        extra_args.extend(["--reasoning", "on"])
    args.extend(extra_args)
    image_max_tokens = (model_profile or {}).get("image_max_tokens")
    if mmproj_path and isinstance(image_max_tokens, int) and image_max_tokens > 0:
        if not any(
            token.split("=", 1)[0].casefold() == "--image-max-tokens"
            for token in extra_args
        ):
            args.extend(["--image-max-tokens", str(image_max_tokens)])
    if speculative and draft_path:
        args.extend(
            [
                "--model-draft",
                draft_path,
                "--spec-type",
                str(speculative["type"]),
                "--spec-draft-n-max",
                str(speculative["n_max"]),
            ]
        )
    if control_vector and control_vector_path:
        scale = float(control_vector["scale"])
        scale_text = str(int(scale)) if scale.is_integer() else repr(scale)
        # NOTE: the value is "<windows path>:1.0" style (drive-letter colon
        # plus scale colon).  A --cvec-mode-capable build must split at the
        # last colon; upstream's split(':') rejects Windows absolute paths.
        args.extend(
            [
                "--control-vector-scaled",
                f"{control_vector_path}:{scale_text}.0" if scale.is_integer() else f"{control_vector_path}:{scale_text}",
                "--cvec-mode",
                str(control_vector["mode"]),
                "--control-vector-layer-range",
                str(control_vector["layer_range"][0]),
                str(control_vector["layer_range"][1]),
            ]
        )
    # MTP flags are generated only from the resolved profile capability and
    # artifact state.  Never add spec-draft-n-max here; llama.cpp owns its
    # current default (3) and AoiTalk does not persist a tuning knob for it.
    settings = _llama_cpp_settings_with_mtp_cli_capability(
        settings,
        executable,
        model_profile=model_profile,
    )
    mtp_ready = bool(settings.get("mtp_enabled")) and bool(
        settings.get("mtp_available")
    )
    effective_model_file = model_file
    if mtp_ready:
        mtp_mode = str(settings.get("mtp_mode") or "").strip().lower()
        if mtp_mode == "embedded":
            variant_metadata = llama_cpp_mtp_metadata(profile=model_profile) or {}
            if bool(variant_metadata.get("embedded_in_primary")):
                # Some upstream GGUFs store the MTP/NextN tensors in the
                # selected primary model itself.  Keep the ordinary --model
                # path and only enable the profile-owned speculative decoder.
                if not _llama_cpp_regular_non_symlink_file(Path(model_file)):
                    mtp_ready = False
            else:
                variant_model_path = str(
                    settings.get("mtp_variant_model_path") or ""
                ).strip()
                variant_decl = variant_metadata.get("embedded_variant")
                variant_files = (
                    [str(item).strip() for item in variant_decl.get("filenames", [])]
                    if isinstance(variant_decl, dict)
                    and isinstance(variant_decl.get("filenames"), (list, tuple))
                    else []
                )
                variant_primary = (
                    str(variant_decl.get("primary_filename") or "").strip()
                    if isinstance(variant_decl, dict)
                    else ""
                )
                variant_path_obj = Path(variant_model_path).expanduser()
                variant_complete = bool(
                    variant_model_path
                    and variant_primary
                    and variant_path_obj.name == variant_primary
                    and variant_files
                    and all(
                        _llama_cpp_regular_non_symlink_file(
                            variant_path_obj.parent / filename
                        )
                        for filename in variant_files
                    )
                )
                if variant_complete:
                    # The variant has already been checked as a complete exact
                    # shard set by the profile resolver.  It is intentionally
                    # not passed through base-profile filename validation: the
                    # selected profile identity remains the original 3-shard
                    # Flash model while the effective GGUF is the derived bundle.
                    effective_model_file = variant_model_path
                else:
                    # A stale/incomplete computed projection must never turn into
                    # a speculative launch.  Keep the base model and omit all MTP
                    # flags if the embedded primary disappeared between resolve
                    # and launch.
                    mtp_ready = False
        if mtp_ready:
            # Replace the model value assembled above only after every MTP
            # compatibility gate has passed.  Companion mode intentionally
            # keeps the original base model and adds its sidecar below.
            args[args.index("--model") + 1] = effective_model_file
            args.extend(["--spec-type", "draft-mtp"])
            artifact_path = str(settings.get("mtp_artifact_path") or "").strip()
            if artifact_path:
                args.extend(["--spec-draft-model", artifact_path])
    for required_arg in (
        list(model_profile.get("required_args") or []) if model_profile else []
    ):
        # Keep required flags (notably --jinja) at the end of the argv even
        # when a profile also lists them in default_args.  This preserves the
        # established launch contract while keeping generated MTP flags
        # adjacent to the user extras.
        required_text = str(required_arg)
        args = [item for item in args if item != required_text]
        args.append(required_text)
    return args, project_root or HOME_ROOT


def _llama_cpp_launch_args(
    config: object | None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
) -> list[str]:
    """Build the argv array for tests and callers that do not need cwd."""

    return _llama_cpp_launch_plan(
        config,
        model=model,
        overrides=overrides,
        is_windows=is_windows,
    )[0]


def _is_selected_local_model_running(model_ids: set[str], expected_ids: set[str]) -> bool:
    return bool(model_ids.intersection(expected_ids))


def _write_process_console_chunk(chunk: bytes) -> None:
    """Best-effort write one child-process output chunk to the parent console.

    The service manager may run without a console (for example when launched
    by a desktop host), and test doubles often expose a text-only ``stdout``.
    Console failures must never terminate the output reader: the persistent
    model log remains useful even when the parent stream is closed.
    """

    stdout = sys.stdout
    if stdout is None:
        return

    try:
        buffer = getattr(stdout, "buffer", None)
    except Exception:
        # A partially closed/invalid stream can even fail while looking up
        # ``buffer``.  Fall back to the text API where possible.
        buffer = None

    try:
        if buffer is not None:
            buffer.write(chunk)
            buffer.flush()
            return

        stdout.write(chunk.decode("utf-8", errors="replace"))
        stdout.flush()
    except (BrokenPipeError, OSError, ValueError, AttributeError, TypeError):
        # Broken/closed parent consoles are expected during shutdown.  The
        # tee reader intentionally swallows this so it can continue draining
        # the child's pipe and writing the file log.
        return
    except Exception:
        # Custom console wrappers may raise a non-standard exception.  Treat
        # those exactly like the standard closed-pipe failures above.
        return


def _tee_process_output(stream: object, log_file: object) -> None:
    """Drain a binary child stream to both the persistent log and console.

    Only this daemon reader owns ``stream`` and ``log_file`` in mirror mode.
    A failure on either destination is isolated from the read loop so a full
    or closed destination cannot leave the child's PIPE blocked.
    """

    log_failed = False
    try:
        while True:
            try:
                chunk = stream.read(4096)  # type: ignore[attr-defined]
            except Exception:
                # There is no useful recovery for a failed child stream.  The
                # finally block still releases both handles best-effort.
                break
            if not chunk:
                break

            if not log_failed:
                try:
                    log_file.write(chunk)  # type: ignore[attr-defined]
                    log_file.flush()  # type: ignore[attr-defined]
                except Exception:
                    # Continue draining to EOF even if disk/log I/O fails.
                    log_failed = True

            try:
                _write_process_console_chunk(chunk)
            except Exception:
                # The helper itself is defensive, but a monkeypatch or
                # unusual wrapper must not stop the file/PIPE drain either.
                pass
    finally:
        try:
            stream.close()  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            log_file.close()  # type: ignore[attr-defined]
        except Exception:
            pass


def _rollback_process_after_tee_start_failure(proc: subprocess.Popen) -> None:
    """Stop a child when its mirror reader could not be started.

    This path is intentionally best-effort.  It is only used after Popen has
    succeeded but before the process is tracked, so leaving the child alive
    would risk a permanently blocked stdout PIPE.
    """

    try:
        terminate = getattr(proc, "terminate", None)
        if callable(terminate):
            terminate()
    except Exception:
        pass

    try:
        wait = getattr(proc, "wait", None)
        if callable(wait):
            wait(timeout=1)
    except Exception:
        # If termination did not complete promptly, force-kill below.
        pass

    still_running = True
    try:
        poll = getattr(proc, "poll", None)
        if callable(poll):
            still_running = poll() is None
    except Exception:
        still_running = True

    if still_running:
        try:
            kill = getattr(proc, "kill", None)
            if callable(kill):
                kill()
        except Exception:
            pass
        try:
            wait = getattr(proc, "wait", None)
            if callable(wait):
                wait(timeout=1)
        except Exception:
            pass

    try:
        stream = getattr(proc, "stdout", None)
        if stream is not None:
            stream.close()
    except Exception:
        pass


def _start_logged_openai_compatible_process(
    args: list[str],
    *,
    cwd: Path,
    log_path: Path,
    mirror_to_parent_console: bool = False,
    create_new_console_on_windows: bool = True,
    console_title: str | None = None,
    env_overrides: dict[str, str] | None = None,
    hide_window: bool = False,
) -> subprocess.Popen:
    from src.utils.log_housekeeping import rotate_log_if_over_size

    log_path.parent.mkdir(parents=True, exist_ok=True)
    rotate_log_if_over_size(log_path)
    log_file = log_path.open("ab")
    popen_kwargs: dict[str, object] = {
        "cwd": str(cwd),
        "stdout": subprocess.PIPE if mirror_to_parent_console else log_file,
        "stderr": subprocess.STDOUT,
    }
    if env_overrides:
        popen_kwargs["env"] = {**os.environ, **env_overrides}
    if mirror_to_parent_console:
        # Keep the parent-side pipe unbuffered so partial llama.cpp output is
        # forwarded without waiting for a BufferedReader fill threshold.
        popen_kwargs["bufsize"] = 0
    if (
        _IS_WINDOWS
        and not mirror_to_parent_console
        and create_new_console_on_windows
    ):
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
    elif _IS_WINDOWS and hide_window:
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    elif not _IS_WINDOWS:
        popen_kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(args, **popen_kwargs)
    except BaseException:
        try:
            log_file.close()
        except Exception:
            pass
        raise

    if mirror_to_parent_console:
        stream = getattr(proc, "stdout", None)
        if stream is None:
            try:
                log_file.close()
            except Exception:
                pass
            _rollback_process_after_tee_start_failure(proc)
            raise RuntimeError("llama.cpp stdout PIPEを取得できませんでした")
        try:
            reader = threading.Thread(
                target=_tee_process_output,
                args=(stream, log_file),
                daemon=True,
                name="llama-cpp-output-tee",
            )
            reader.start()
        except BaseException:
            # The tee thread owns the handles only after a successful start;
            # roll back Popen without leaving a child blocked on its PIPE.
            try:
                log_file.close()
            except Exception:
                pass
            _rollback_process_after_tee_start_failure(proc)
            raise
    else:
        # Preserve the existing ownership contract for exo/MLX and callers
        # that do not opt into mirroring.
        log_file.close()
    _track_child_process(proc, openai_compatible_local=True)
    if (
        console_title
        and _IS_WINDOWS
        and not popen_kwargs.get("creationflags")
        and isinstance(proc, subprocess.Popen)
    ):
        from src.utils.process_identity import label_child_console_async

        label_child_console_async(
            proc.pid, console_title.replace("{pid}", str(proc.pid))
        )
    return proc


def _start_llama_cpp_visible_console(
    log_path: Path,
) -> subprocess.Popen | None:
    """Tail the persistent llama log in an independent Windows terminal.

    Keep the worker's stdout/stderr file-only: attaching a new console or
    parent-owned pipe directly to llama-server can stall CUDA startup.
    Closing the companion terminal stops only its read-only viewer.
    """

    if not _IS_WINDOWS:
        return None
    enabled = os.getenv("AOITALK_LLAMA_CPP_VISIBLE_CONSOLE", "1").strip().lower()
    if enabled in {"0", "false", "no", "off"}:
        return None

    powershell = shutil.which("powershell.exe")
    if powershell is None:
        logger.warning("llama.cpp visible console requires Windows PowerShell")
        return None

    script = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "$Host.UI.RawUI.WindowTitle = 'AoiTalk llama.cpp'; "
        "Get-Content -LiteralPath $env:AOITALK_LLAMA_CPP_LOG_PATH "
        "-Encoding UTF8 -Tail 300 -Wait"
    )
    console_env = os.environ.copy()
    # Pass the literal path through the environment, never interpolate it
    # into shell source. The model retains its separate file-only handles.
    console_env["AOITALK_LLAMA_CPP_LOG_PATH"] = str(log_path)
    try:
        # Do not pass stdin/stdout/stderr: any explicit std handle makes
        # Popen inherit the parent's (often file-redirected) handles for the
        # others, and the new console would stay blank.  Without them the
        # console uses its own handles.
        console = subprocess.Popen(
            ["cmd.exe", "/d", "/c", "call", powershell, "-NoLogo", "-NoProfile", "-Command", script],
            cwd=str(log_path.parent),
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            env=console_env,
        )
    except (OSError, ValueError) as exc:
        logger.warning("llama.cpp visible console could not be opened: %s", exc)
        return None
    _track_child_process(console, openai_compatible_local=False)
    return console


def _watch_llama_cpp_visible_console(
    worker: subprocess.Popen,
    console: subprocess.Popen,
) -> None:
    """Close the log-tail window when the llama worker exits."""

    try:
        worker.wait()
    except Exception:
        return
    try:
        from src.service_manager import _remove_tracked_process, _terminate_process_tree

        _terminate_process_tree(console)
        _remove_tracked_process(console)
    except Exception:
        logger.debug("llama.cpp visible console cleanup failed", exc_info=True)


def _set_llama_cpp_startup_state(proc: object, state: str) -> None:
    """Serialize ready confirmation with a guarded loader's failure claim."""

    lock = getattr(proc, "_aoi_llama_cpp_startup_state_lock", None)
    if lock is None:
        setattr(proc, "_aoi_local_readiness_state", state)
        return
    with lock:
        current = getattr(proc, "_aoi_local_readiness_state", "")
        if state == "loading" and current in {"ready", "failed"}:
            return
        if state == "ready":
            if current == "failed":
                raise RuntimeError(
                    getattr(proc, "_aoi_local_startup_guard_error", "")
                    or "llama.cppの起動guardがモデルロードを停止しました。"
                )
            if proc.poll() is not None:
                raise RuntimeError("llama-serverがready確定前に終了しました。")
        setattr(proc, "_aoi_local_readiness_state", state)


def _watch_llama_cpp_startup_memory(
    proc: subprocess.Popen,
    *,
    base_url: str,
    model_alias: str,
    minimum_available_gib: float,
    timeout_seconds: float,
) -> None:
    """Bound the load of this newly owned process and retain a RAM reserve."""

    import psutil

    lock = getattr(proc, "_aoi_llama_cpp_startup_state_lock", None)
    if lock is None:
        # Production creates this before starting the guard thread.  This
        # fallback also keeps standalone guard integrations synchronized.
        lock = threading.Lock()
        proc._aoi_llama_cpp_startup_state_lock = lock
    deadline = time.monotonic() + timeout_seconds
    while proc.poll() is None:
        served_ids = _local_openai_model_ids_exact(base_url)
        reason = None
        with lock:
            # A slow probe can return an old empty response after a normal
            # waiter confirmed ready or an API switch ended this process.
            # Recheck both after HTTP and claim failure under the same lock
            # used by that waiter; the probe alone cannot authorize a stop.
            if proc.poll() is not None or getattr(
                proc, "_aoi_local_readiness_state", ""
            ) in {"ready", "failed"}:
                return
            if model_alias in served_ids:
                proc._aoi_local_readiness_state = "ready"
                return
            available_gib = psutil.virtual_memory().available / 2**30
            if available_gib < minimum_available_gib:
                reason = (
                    "llama.cppのモデルロードを停止しました。"
                    f"空きRAM {available_gib:.1f}GiBが保護下限"
                    f" {minimum_available_gib:g}GiBを下回りました。"
                )
            elif time.monotonic() >= deadline:
                reason = f"llama.cppのモデルロードが{timeout_seconds:g}秒でtimeoutしました。"
            if reason is not None:
                proc._aoi_local_readiness_state = "failed"
                proc._aoi_local_startup_guard_error = reason
        if reason is None:
            time.sleep(1)
            continue
        # This guard receives only the Popen created by _start_llama_cpp_server;
        # it never searches for, or stops, a different endpoint's process.
        logger.error("%s alias=%s", reason, model_alias)
        from src.service_manager import _terminate_process_tree

        _terminate_process_tree(proc)
        return


def _start_llama_cpp_server(
    project_root: Path,
    config: object | None = None,
    *,
    model: str | None = None,
    overrides: dict[str, object] | None = None,
    is_windows: bool | None = None,
    watch_readiness: bool = False,
) -> subprocess.Popen:
    selected_model = _llama_cpp_selected_model(config, model)
    profile = llama_cpp_model_profile(selected_model) or {}
    minimum_available_gib = float(profile.get("startup_min_available_memory_gib") or 0)
    startup_guard_settings = None
    if minimum_available_gib > 0:
        import psutil

        minimum_initial_gib = float(profile.get("startup_min_initial_available_memory_gib") or 0)
        available_gib = psutil.virtual_memory().available / 2**30
        if available_gib < minimum_initial_gib:
            raise RuntimeError(
                "llama.cppのモデル起動には空きRAM"
                f" {minimum_initial_gib:g}GiBが必要です（現在 {available_gib:.1f}GiB）。"
            )
        startup_guard_settings = _llama_cpp_settings(
            config, model=model, overrides=overrides, is_windows=is_windows,
        )
    args, cwd = _llama_cpp_launch_plan(
        config,
        project_root=project_root,
        model=model,
        overrides=overrides,
        is_windows=is_windows,
    )
    # Capture the executable identity and exact embedded shard set at the end
    # of preflight.  The final checks immediately before Popen avoid a second
    # full launch-plan pass on every request while still closing the common
    # installer/race window.  If an embedded shard disappears, recompute once
    # so the fallback is the original base model with no speculative flags.
    planned_executable_identity = _llama_cpp_executable_identity(
        str(args[0]) if args else ""
    )
    planned_model_path = ""
    try:
        planned_model_path = str(args[args.index("--model") + 1])
    except (ValueError, IndexError):
        pass
    if "--spec-type" in args and planned_model_path:
        profile = llama_cpp_model_profile(selected_model)
        metadata = llama_cpp_mtp_metadata(profile=profile)
        variant = metadata.get("embedded_variant") if metadata else None
        variant_files = (
            [str(item).strip() for item in variant.get("filenames", [])]
            if isinstance(variant, dict)
            and isinstance(variant.get("filenames"), (list, tuple))
            else []
        )
        if (
            metadata
            and str(metadata.get("mode") or "").strip().lower() == "embedded"
            and variant_files
        ):
            model_path_obj = Path(planned_model_path).expanduser()
            if not all(
                _llama_cpp_regular_non_symlink_file(
                    model_path_obj.parent / filename
                )
                for filename in variant_files
            ):
                args, cwd = _llama_cpp_launch_plan(
                    config,
                    project_root=project_root,
                    model=model,
                    overrides=overrides,
                    is_windows=is_windows,
                )
                planned_executable_identity = _llama_cpp_executable_identity(
                    str(args[0]) if args else ""
                )
    current_executable_identity = _llama_cpp_executable_identity(
        str(args[0]) if args else ""
    )
    if (
        planned_executable_identity is not None
        and current_executable_identity != planned_executable_identity
    ):
        args, cwd = _llama_cpp_launch_plan(
            config,
            project_root=project_root,
            model=model,
            overrides=overrides,
            is_windows=is_windows,
        )
    proc = _start_logged_openai_compatible_process(
        args,
        cwd=cwd,
        log_path=_models_log_dir(project_root) / "llama_cpp.log",
        # Managed llama.cpp requires file-only logging (no PIPE) and no
        # CREATE_NEW_CONSOLE: observed Windows launches can stall CUDA loading.
        # Generic exo/MLX/FreeToken behavior remains unchanged.
        mirror_to_parent_console=False,
        create_new_console_on_windows=False,
    )
    # Keep model loading on the stable file handle, then expose that same
    # stream in a separate visible console on real Windows launches.  Test
    # doubles are intentionally excluded from the companion process.
    try:
        is_real_process = isinstance(proc, subprocess.Popen)
    except TypeError:
        # Tests and embedding hosts may replace ``subprocess.Popen`` with a
        # factory function; such doubles must not open a real console.
        is_real_process = False
    if _IS_WINDOWS and is_real_process:
        console = _start_llama_cpp_visible_console(
            _models_log_dir(project_root) / "llama_cpp.log"
        )
        if console is not None:
            try:
                setattr(proc, "_aoi_llama_cpp_console_process", console)
                threading.Thread(
                    target=_watch_llama_cpp_visible_console,
                    args=(proc, console),
                    daemon=True,
                    name="llama-cpp-visible-console",
                ).start()
            except Exception:
                try:
                    from src.service_manager import _terminate_process_tree

                    _terminate_process_tree(console)
                except Exception:
                    logger.debug(
                        "llama.cpp visible console rollback failed",
                        exc_info=True,
                    )
    # Keep endpoint ownership attached to the tracked process itself.  The
    # persisted config can change before a hot-switch validation runs, so
    # consulting the current config alone could incorrectly claim a new port
    # listener as our old process.
    try:
        setattr(
            proc,
            "_aoi_llama_cpp_base_url",
            _llama_cpp_base_url(
                config,
                model=model,
                overrides=overrides,
                is_windows=is_windows,
            ),
        )
        setattr(proc, "_aoi_local_runtime", "llama_cpp")
        # Record the final plan, including any compatibility fallback. Config
        # and env may change while this PID keeps running the original exe.
        setattr(proc, "_aoi_local_executable", str(args[0]) if args else "")
        setattr(
            proc,
            "_aoi_local_base_url",
            _llama_cpp_base_url(
                config,
                model=model,
                overrides=overrides,
                is_windows=is_windows,
            ),
        )
        settings = _llama_cpp_settings(
            config,
            model=model,
            overrides=overrides,
            is_windows=is_windows,
        )
        setattr(
            proc,
            "_aoi_local_model_alias",
            str(settings.get("model_alias") or "").strip(),
        )
        from ._process_utils import _record_owned_local_runtime_process

        _record_owned_local_runtime_process(
            proc,
            runtime="llama_cpp",
            model=str(getattr(proc, "_aoi_local_model_alias", "") or ""),
            endpoint=str(getattr(proc, "_aoi_local_base_url", "") or ""),
        )
    except Exception:
        logger.debug("llama.cpp process endpoint metadataを設定できません", exc_info=True)
    if is_real_process and (minimum_available_gib > 0 or watch_readiness):
        if startup_guard_settings is None:
            startup_guard_settings = settings
        proc._aoi_llama_cpp_startup_state_lock = threading.Lock()
        guard = threading.Thread(
            target=_watch_llama_cpp_startup_memory,
            kwargs={
                "proc": proc,
                "base_url": str(getattr(proc, "_aoi_local_base_url", "")),
                "model_alias": str(getattr(proc, "_aoi_local_model_alias", "")),
                "minimum_available_gib": minimum_available_gib,
                "timeout_seconds": float(startup_guard_settings["readiness_timeout"]),
            },
            daemon=True,
            name="llama-cpp-startup-memory",
        )
        try:
            guard.start()
        except BaseException:
            from src.service_manager import _terminate_process_tree

            _terminate_process_tree(proc)
            raise
    logger.info(
        "llama-server started (PID %s)",
        proc.pid,
        extra=FILE_ONLY_LOG_EXTRA,
    )
    return proc


def _start_freetoken_server(
    project_root: Path,
    config: object | None = None,
    *,
    model: str | None = None,
    is_windows: bool | None = None,
) -> subprocess.Popen:
    args, cwd = _freetoken_launch_plan(
        config,
        project_root=project_root,
        model=model,
        is_windows=is_windows,
    )
    proc = _start_logged_openai_compatible_process(
        args,
        cwd=cwd,
        log_path=_models_log_dir(project_root) / "freetoken.log",
    )
    settings = _freetoken_settings(
        config,
        model=model,
        is_windows=is_windows,
    )
    try:
        setattr(proc, "_aoi_local_runtime", "freetoken")
        setattr(
            proc,
            "_aoi_local_base_url",
            _freetoken_base_url(
                config,
                model=model,
                is_windows=is_windows,
            ),
        )
        setattr(
            proc,
            "_aoi_local_model_alias",
            str(settings.get("model_alias") or "").strip(),
        )
    except Exception:
        logger.debug("FreeToken process metadataを設定できません", exc_info=True)
    logger.info(
        "FreeToken server started (PID %s)",
        proc.pid,
        extra=FILE_ONLY_LOG_EXTRA,
    )
    return proc


def _start_exo_server(
    project_root: Path,
    config: object | None = None,
) -> None:
    args, cwd = _exo_launch_plan(config, project_root)
    proc = _start_logged_openai_compatible_process(
        args,
        cwd=cwd,
        log_path=_models_log_dir(project_root) / "exo.log",
    )
    logger.info(
        "Started exo OpenAI-compatible server (PID %s)",
        proc.pid,
        extra=FILE_ONLY_LOG_EXTRA,
    )


def _start_mlx_lm_server(
    project_root: Path,
    config: object | None = None,
) -> None:
    args, cwd = _mlx_lm_launch_plan(config)
    proc = _start_logged_openai_compatible_process(
        args,
        cwd=cwd,
        log_path=_models_log_dir(project_root) / "mlx_lm.log",
    )
    logger.info(
        "Started MLX LM OpenAI-compatible server (PID %s)",
        proc.pid,
        extra=FILE_ONLY_LOG_EXTRA,
    )
