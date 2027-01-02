"""追加の OpenAI 互換提供元の登録先。

本体はこのモジュールだけを参照する。追加の提供元を持たない配布版では一覧が空になり、
どの関数も「対象なし」を返すので、呼び出し側に分岐を足さなくてよい。
実装モジュールの属性は参照のたびに引き直す(差し替えがそのまま効く)。
"""
from __future__ import annotations

from typing import Any

_IMPL: Any = None
# edition:personal begin free-team
from . import free_cloud_providers as _IMPL  # noqa: E402
# edition:personal end free-team

_EMPTY_VALUES: dict[str, Any] = {
    "PROVIDERS": {},
    "PROVIDER_IDS": (),
    "ENV_MAPPINGS": {},
    "CONFIG_KEY_PREFIXES": (),
    "ANONYMOUS_KEY": "",
}

_EMPTY_FUNCTIONS: dict[str, Any] = {
    "is_extension_provider": lambda *args, **kwargs: False,
    "available": lambda *args, **kwargs: False,
    "configured_key": lambda *args, **kwargs: "",
    "unavailable_reason": lambda *args, **kwargs: None,
    "allowed_model_ids": lambda *args, **kwargs: (),
    "resolved_base_url": lambda *args, **kwargs: "",
    "native_job_models": lambda *args, **kwargs: (),
    "catalog_models": lambda *args, **kwargs: [],
    "provider_spec": lambda *args, **kwargs: None,
    "native_job_tools_allowed": lambda *args, **kwargs: False,
    "native_reasoning_replay_required": lambda *args, **kwargs: False,
    "default_response_timeout": lambda *args, **kwargs: None,
    "response_matches_request": lambda *args, **kwargs: True,
    "substituted_any": lambda *args, **kwargs: False,
    "key_fingerprint": lambda *args, **kwargs: "",
    # deployment_resolver がモジュール読込時に名前で import する。欠けると配布版は起動も生成もできない。
    "default_model": lambda *args, **kwargs: "",
}

#: 本体側の呼び名と実装側の関数名が違うもの。
_IMPL_NAMES: dict[str, str] = {}
# edition:personal begin free-team
_IMPL_NAMES["is_extension_provider"] = "is_free_cloud"
# edition:personal end free-team


def __getattr__(name: str) -> Any:
    if _IMPL is not None:
        return getattr(_IMPL, _IMPL_NAMES.get(name, name))
    if name in _EMPTY_VALUES:
        return _EMPTY_VALUES[name]
    if name in _EMPTY_FUNCTIONS:
        return _EMPTY_FUNCTIONS[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
