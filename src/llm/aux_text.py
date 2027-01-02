"""題名・要約などの補助テキスト生成に使える追加経路の窓口。

本体はこのモジュールだけを参照する。追加経路を持たない配布版では
``should_use`` が常に False を返し、呼び出し側は従来の経路へ進む。
実装モジュールの属性は呼び出しのたびに引き直す(差し替えがそのまま効く)。
"""
from __future__ import annotations

from typing import Any

from . import project_privacy
from .project_privacy import PROJECT_PRIVACY_UNRESOLVED

__all__ = [
    "PROJECT_PRIVACY_UNRESOLVED", "LOG_NAME", "UNRESOLVED_KEY", "resolve_session_project_metadata",
    "should_use", "within_gate", "complete",
]

_IMPL: Any = None
#: ログに出す経路名と、方針を読めなかったことを project_metadata に残すキー。
LOG_NAME = "aux"
UNRESOLVED_KEY = "_aux_unresolved"
#: 実装モジュールが持つ関数の名前。追加経路と一緒に設定する。
_SHOULD_USE = _WITHIN_GATE = _COMPLETE = ""
# edition:personal begin free-team
from . import hiapi_text as _IMPL  # noqa: E402

LOG_NAME = "hiapi_aux"
UNRESOLVED_KEY = "_hiapi_aux_unresolved"
_SHOULD_USE = "should_use_hiapi_aux"
_WITHIN_GATE = "hiapi_aux_payload_within_gate"
_COMPLETE = "hiapi_text_complete"
# edition:personal end free-team


async def resolve_session_project_metadata(session: Any) -> tuple[dict[str, Any] | None, bool]:
    source = _IMPL if _IMPL is not None else project_privacy
    return await source.resolve_session_project_metadata(session)


async def should_use(config: Any, **options: Any) -> bool:
    if _IMPL is None:
        return False
    return await getattr(_IMPL, _SHOULD_USE)(config, **options)


def within_gate(config: Any, **options: Any) -> bool:
    return False if _IMPL is None else getattr(_IMPL, _WITHIN_GATE)(config, **options)


async def complete(config: Any, **options: Any) -> str:
    if _IMPL is None:
        raise RuntimeError("補助テキスト生成の追加経路はありません")
    return await getattr(_IMPL, _COMPLETE)(config, **options)
