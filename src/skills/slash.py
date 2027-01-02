"""
スキルシステム - スラッシュコマンドによる明示呼び出し

チャットのユーザーメッセージ先頭が `/skill名 入力` 形式のとき、
対象スキル(manual / both)を展開済みプロンプトへ変換する。
"""

from dataclasses import dataclass
from typing import Optional

from .models import SkillDefinition, SkillTriggerMode


@dataclass(frozen=True)
class SkillSlashResolution:
    """One slash invocation rendered from the Skill file as it is now."""

    rendered: str
    skill: SkillDefinition
    input_text: str


def resolve_skill_slash_invocation(
    message: str,
    *,
    project_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Optional[SkillSlashResolution]:
    if not message:
        return None
    stripped = message.strip()
    if not stripped.startswith("/"):
        return None
    body = stripped[1:]
    if not body or body[0].isspace():
        return None
    parts = body.split(None, 1)
    token = parts[0]
    input_text = parts[1].strip() if len(parts) > 1 else ""

    # ``/masking`` is a server-owned literal operation.  It is represented by
    # a canonical Skill YAML for discovery, but it must never
    # be rendered into a prompt by the generic Skill executor.  The request
    # boundary dispatches this token to the local one-way masking service;
    # returning ``None`` here is a defense for older/direct callers that reach
    # the generic resolver without that boundary.
    if token.casefold() == "masking":
        return None

    from .registry import get_skill_registry
    from .loader import load_project_skills, load_user_skills, reload_skill
    from .executor import render_skill
    from ..services.user_skill_scope import skill_owner_key

    registry = get_skill_registry()
    authorized_project_id = str(project_id or "").strip() or None
    if authorized_project_id:
        load_project_skills(authorized_project_id)
    # ``user_id`` は認証済みの送信者だけを渡す。個人スキルは本人の依頼でのみ解決する。
    owner_id = skill_owner_key(user_id)
    if owner_id:
        try:
            if not load_user_skills(owner_id):
                owner_id = None
        except (OSError, ValueError):
            owner_id = None
    lookup = (token, authorized_project_id, *((owner_id,) if owner_id else ()))
    skill = registry.get_by_alias(*lookup) or registry.get(*lookup)
    if not skill:
        return None

    # Registry state is discovery-only and may be older than the file. A missing or
    # broken file must never fall back to the registered prompt text.
    current = reload_skill(skill)
    if current is None:
        return None

    token_key = token.casefold()
    current_tokens = {
        current.name.casefold(),
        *(
            str(alias).casefold()
            for alias in current.aliases
            if str(alias).strip()
        ),
    }
    if token_key not in current_tokens:
        # An alias removed from the file must not remain executable
        # merely because an older registry object still advertises it.
        return None
    if current.trigger_mode == SkillTriggerMode.AUTO:
        return None

    try:
        rendered = render_skill(current, input_text)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        # A Skill can parse successfully while still containing an invalid
        # Python format template.
        return None
    return SkillSlashResolution(rendered=rendered, skill=current, input_text=input_text)


def resolve_skill_slash_command(
    message: str,
    *,
    project_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Optional[str]:
    """Prompt text only."""
    resolved = resolve_skill_slash_invocation(
        message, project_id=project_id, user_id=user_id,
    )
    return resolved.rendered if resolved is not None else None
