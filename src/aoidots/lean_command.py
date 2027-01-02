"""The explicit /lean command of the desk, which uses the existing global Skill."""
from __future__ import annotations


def is_lean_command(text: str) -> bool:
    tokens = text.lstrip().split(None, 1)
    return bool(tokens and tokens[0].casefold() == "/lean")


def lean_instruction() -> str | None:
    """The canonical workflow. It is a way of working, not a permission."""
    from src.skills.slash import resolve_skill_slash_invocation

    resolution = resolve_skill_slash_invocation("/lean この会話の依頼原文に適用する。仕事のチャットを始める時は、この手順を条件として渡す。")
    return resolution.rendered if resolution is not None and resolution.skill.name == "lean" else None
