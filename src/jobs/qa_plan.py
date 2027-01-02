"""工程を担当する Agent の付与から、workspace で開発できる担当かを判断する。"""
from __future__ import annotations

from typing import Any


def develops_in_workspace(tool_ids: Any) -> bool:
    """workspace へ書き込み、コマンド（build / test）を実行できる付与か。"""
    from .executors.tool_bridge import grants_capability

    return grants_capability(tool_ids, "workspace_write") and grants_capability(tool_ids, "command_execute")
