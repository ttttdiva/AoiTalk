"""クラウド送信時のマスキングを誰に掛けるか。

ユーザーごとの設定は ``external_model_privacy.user_masking.<user_id>`` に持つ。
送信経路が同期的に読めるようにアプリ設定へ置く。未設定なら版の既定に従い、
個人版はアプリ全体の ``external_model_privacy.mode``(既定 direct)、
Enterprise は protected になる。
"""

from __future__ import annotations

import re
from typing import Any

USER_MASKING_KEY = "external_model_privacy.user_masking"

_USER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

# クラウドのAIへ文章を渡さない送信先。毎回確認の対象外(マスキング自体は掛かる)。
_NON_MODEL_PROVIDERS = frozenset(
    {
        "yahoo_realtime",
        "yahoo-search",
        "exa",
        "webex",
        "google_calendar",
        "growi",
        "remote_aoitalk",
        "web_push",
        "youtube",
        "google_speech",
        "heartbeat_webhook",
        "ogp_fetch",
        "weather-api",
        "mcp_external",
        # edition:personal begin voice
        "discord",
        "nijivoice",
        # edition:personal end voice
        # edition:personal begin media
        "spotify",
        "niconico",
        # edition:personal end media
    }
)


def _is_enterprise() -> bool:
    try:
        from ..features import Features

        return bool(Features.is_enterprise())
    except Exception:  # noqa: BLE001
        return False


def current_user_id(explicit: str | None = None) -> str:
    """明示されたユーザーか、実行中のターンのユーザー。"""

    value = str(explicit or "").strip()
    if value:
        return value
    try:
        from .turn_context import get_turn_context

        return str(get_turn_context().user_id or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def user_preference(config: Any, user_id: str | None) -> bool | None:
    """そのユーザーが選んだオン/オフ。選んでいなければ ``None``。"""

    value = str(user_id or "").strip()
    if not value or not _USER_ID_RE.fullmatch(value):
        return None
    from .outbound_privacy_service import _get

    table = _get(config, USER_MASKING_KEY, None)
    if not isinstance(table, dict):
        return None
    stored = table.get(value)
    return stored if type(stored) is bool else None


def set_user_preference(config: Any, user_id: str, enabled: bool) -> bool:
    """保存して反映する。成功した時だけ ``True``。"""

    value = str(user_id or "").strip()
    if not _USER_ID_RE.fullmatch(value) or type(enabled) is not bool:
        return False
    key = f"{USER_MASKING_KEY}.{value}"
    save = getattr(config, "save_to_file", None)
    if callable(save):
        return bool(save(key, enabled))
    return False


def apply_user_preference(mode: str, preference: bool | None) -> str:
    """全体の方針にユーザーの選択を重ねる。``local_only`` は緩められない。"""

    if preference is True and mode == "direct":
        return "protected"
    if preference is False and mode == "protected":
        return "direct"
    return mode


def default_enabled(config: Any) -> bool:
    """ユーザーが何も選んでいない時にマスキングが掛かるか。"""

    from .outbound_privacy_service import privacy_config

    return privacy_config(config).mode != "direct"


def masking_status(config: Any, user_id: str | None) -> dict[str, Any]:
    """設定画面に出す状態。判断モデルは接続先が決まるかだけを見る(起動は確かめない)。"""

    preference = user_preference(config, user_id)
    default = default_enabled(config)
    judge: dict[str, Any] = {"configured": False, "model": ""}
    try:
        from .masking_judge import resolve_judge_route

        route = resolve_judge_route(config)
        judge = {"configured": True, "model": route.model}
    except Exception:  # noqa: BLE001 - 画面には未設定とだけ出す
        pass
    return {
        "enabled": default if preference is None else preference,
        "default": default,
        "judge": judge,
    }


def strict_masking(config: Any, user_id: str | None) -> bool:
    """文脈判断と送信前の毎回確認を必須にするか。

    Enterprise と、自分でオンにしたユーザーが対象。個人版で従来から
    ``protected`` を使っているだけの設定は、挙動を変えない。
    """

    preference = user_preference(config, user_id)
    if preference is False:
        return False
    return preference is True or _is_enterprise()


def is_model_provider(provider: str) -> bool:
    """文章がクラウドのAIに渡る送信先か。知らない送信先は渡る側に数える。"""

    return str(provider or "").strip().lower() not in _NON_MODEL_PROVIDERS
