"""Upgrade active, non-paid legacy Sol route selections without rewriting history."""
from __future__ import annotations

from typing import Any

OLD_SOL_MODEL = "gpt-5.6-sol"
CURRENT_SOL_MODEL = "gpt-6.1-sol"


def upgrade_sol_routes(value: Any) -> Any:
    """Copy route trees, preserving effort, order and billing policy."""
    if isinstance(value, list):
        return [upgrade_sol_routes(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: upgrade_sol_routes(item) for key, item in value.items()}
    if (
        value.get("provider") in {"openai", "codex-cli"}
        and value.get("model") == OLD_SOL_MODEL
        and value.get("billing") != "paid"
        and value.get("billing_mode") != "paid"
    ):
        result["provider"] = "openai"
        result["model"] = CURRENT_SOL_MODEL
    return result
