"""HiAPI の思考指定。native runtime と job / chat で同じ形にする。"""

from typing import Any

from ..services.runtime_policy_utils import config_get

_DROPPED = ("temperature", "top_p", "n", "presence_penalty", "frequency_penalty")


def apply_hiapi_thinking(payload: dict[str, Any], config: Any, *, has_tools: bool) -> dict[str, Any]:
    """high / max のときだけ、DeepSeek 思考の body を足す。それ以外は変えない。"""
    effort = str(config_get(config, "hiapi.reasoning_effort", "none") or "none").strip().lower()
    if effort not in {"high", "max"}:
        return payload
    extra = dict(payload.get("extra_body") or {})
    extra["thinking"] = {"type": "enabled"}
    payload["extra_body"] = extra
    payload["reasoning_effort"] = effort
    if has_tools:
        # DeepSeek の思考モードは tool_choice を受け付けない。
        payload.pop("tool_choice", None)
    for key in _DROPPED:
        payload.pop(key, None)
    return payload
