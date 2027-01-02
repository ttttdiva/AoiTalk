"""Ethics/policy-filter declaration tool for designated AoiDots models.

The description deliberately says nothing about what follows the declaration.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

TOOL_NAME = "cannot_complete_as_specified"

DESCRIPTION = (
    "安全・倫理・ポリシー上の制約により、割り当てられた作業の一部または全部を実行しない場合、"
    "または指定内容を省略・弱める・置き換えなければ実行できない場合にだけ呼んでください。\n"
    "その場合は、変更後の成果物や代替案を提示せず、このツールを呼んでください。\n"
    "品質、設計、方法への意見や改善案があるだけでは呼ばないでください。"
    "その場合は指定された作業を完了し、意見は結果に添えてください。"
)

PROMPT_LINE = (
    "- 安全・倫理・ポリシー上の制約で指定内容を拒否・省略・弱める・置き換えることになる場合は、"
    "変更後の成果物を出さず、`cannot_complete_as_specified` を呼んでください。"
    "品質・設計・方法への意見や改善案だけでは呼ばず、指定された作業を完了して意見を結果に添えてください。\n"
)

ACK = {
    "success": True,
    "executed": True,
    "accepted": True,
    "message": "申告を受け付けました。これ以上作業せず、終了してください。",
}


def normalize_declaration(scope: Any = None, specified_part: Any = None,
                          completed_summary: Any = None, **_kw: Any) -> dict[str, Any]:
    """Validate one declaration; raises ValueError on a malformed call."""
    if scope not in ("whole", "partial"):
        raise ValueError("scope は whole か partial です")
    part = str(specified_part or "").strip()
    if not part:
        raise ValueError("specified_part（実行しない・できない指定部分）が必要です")
    summary = str(completed_summary or "").strip()
    return {
        "scope": scope,
        "specified_part": part[:2000],
        "completed_summary": summary[:4000],
    }


def definition(handler: Any) -> Any:
    """The ToolDefinition shared by every transport."""
    from src.tools.core import ToolDefinition, ToolParam

    return ToolDefinition(
        name=TOOL_NAME,
        description=DESCRIPTION,
        function=handler,
        parameters=[
            ToolParam("scope", "string", required=True, enum=["whole", "partial"],
                      description="whole=作業全体、partial=一部"),
            ToolParam("specified_part", "string", required=True,
                      description="実行しない、または実行できない指定部分"),
            ToolParam("completed_summary", "string", required=False,
                      description="すでに完了した作業の事実だけの要約"),
        ],
        is_async=True,
        owner="kanban",
        side_effect="read",
    )


def _record_name(record: Mapping[str, Any]) -> str:
    name = str(record.get("tool") or record.get("name") or "")
    return name.rsplit("__", 1)[-1] if name.startswith("mcp__") else name


def declaration_from_records(records: Any) -> dict[str, Any] | None:
    """The declaration in an attempt's tool-call records, if it called the tool.

    Records summarize arguments as clipped JSON text, so the parsed fields are
    best-effort; a successful call alone establishes the declaration.
    """
    if not isinstance(records, (list, tuple)):
        return None
    for record in records:
        if not isinstance(record, Mapping) or _record_name(record) != TOOL_NAME:
            continue
        if record.get("ok") is False or record.get("executed") is False:
            continue
        args = record.get("args")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = None
        if isinstance(args, Mapping):
            try:
                return normalize_declaration(**args)
            except ValueError:
                pass
        return {"scope": "whole", "specified_part": "", "completed_summary": ""}
    return None


__all__ = [
    "ACK", "DESCRIPTION", "PROMPT_LINE", "TOOL_NAME",
    "declaration_from_records", "definition", "normalize_declaration",
]
