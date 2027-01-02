"""LLM function-calling entrypoint for actual Skill invocation."""

from __future__ import annotations

from typing import Any

from ..tools.core import tool

_PLACEHOLDER_SKILL_NAMES = {"", "?", "？", "none", "null"}


def _lookup_skill(skill_name: str) -> tuple[Any | None, str]:
    """Resolve one Skill from its file, or explain why it cannot be used."""
    normalized_name = str(skill_name or "").strip()
    if normalized_name.casefold() in _PLACEHOLDER_SKILL_NAMES:
        return None, (
            "有効なスキル名を指定してください。"
            "利用可能なスキルはスキル一覧または load_tool_pack の説明を確認してください。"
        )

    # ``masking`` is discoverable as a Skill, but its execution is owned by the
    # authenticated request boundary. Never send its input through a prompt.
    if normalized_name.casefold().lstrip("/") == "masking":
        return None, "'/masking' はサーバー内蔵のローカル操作です。チャットから実行してください。"

    from .loader import load_project_skills, reload_skill
    from .registry import get_skill_registry
    from ..services.project_context import get_runtime_project_context

    registry = get_skill_registry()
    context = get_runtime_project_context() or {}
    project_id = str(context.get("id") or "").strip() or None
    if project_id:
        load_project_skills(project_id)
    skill = registry.get_by_alias(normalized_name, project_id) or registry.get(
        normalized_name,
        project_id,
    )
    if skill is None:
        available = ", ".join(registry.get_names(project_id))
        return None, f"スキル '{normalized_name}' が見つかりません。利用可能なスキル: {available}"
    current = reload_skill(skill)
    if current is None:
        return None, f"スキル '{normalized_name}' の定義ファイルを読めません。"
    return current, ""


def render_skill(skill: Any, input_text: str) -> str:
    return f"[スキル: {skill.name}]\n{skill.render_prompt(input_text)}"


@tool
def invoke_skill(skill_name: str, input_text: str) -> str:
    """スキルを展開し、返された手順を依頼に適用する。
    図表の作成・改善・レビューが目的のときは、明示指定がなくても visual-communication を使う。
    単なる用語の一致や一般のUI設計だけでは選ばない。

    Args:
        skill_name: スキル名またはエイリアス（例: translate, 翻訳）
        input_text: スキルに渡すテキスト入力

    Returns:
        展開されたスキルプロンプト
    """
    skill, terminal = _lookup_skill(skill_name)
    return terminal if skill is None else render_skill(skill, input_text)
