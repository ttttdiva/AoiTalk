"""会話の作成と一覧で使うキャラクター側の処理。"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import and_, column, not_, or_, select, table

logger = logging.getLogger("src.api.conversation_routes")

# The characters table is owned by src.models.ecc_models, which imports the
# memory package's Base. A lightweight table clause keeps the filter free of that cycle.
_characters = table(
    "characters", column("slug"), column("name"), column("character_type")
)


def roleplay_character_condition():
    """True when the session's character is a roleplay character.

    ``character_name`` normally holds the slug; older rows may hold the display
    name. A slug match decides first, and only a name with no slug match falls
    back to the display name. Unknown or deleted characters are not roleplay.
    """
    from ...memory.models import ConversationSession

    name = ConversationSession.character_name
    slug = _characters.c["slug"]
    kind = _characters.c["character_type"]
    by_slug = select(slug).where(slug == name)
    roleplay_by_slug = select(slug).where(slug == name, kind == "roleplay")
    roleplay_by_name = select(slug).where(_characters.c["name"] == name, kind == "roleplay")
    return or_(
        roleplay_by_slug.exists(),
        and_(~by_slug.exists(), roleplay_by_name.exists()),
    )


def chat_mode_condition(mode: str):
    """``character`` = roleplay sessions, ``agent`` = all others."""
    condition = roleplay_character_condition()
    return condition if mode == "character" else not_(condition)


async def start_conversation(user_id: str, session_id: Any) -> None:
    """Vellium chat creation for every creation route (POST and the client-UUID PUT).

    initSessionForNewChat enables the engine only when the owner opted in for new chats,
    and chats.ts POST / attaches the first character's default LoreBook. Only roleplay
    speakers are considered, and a replayed creation is a no-op. Never fails creation.
    """
    from ...services.character_engine.lorebooks import attach_default
    from ...services.character_engine.service import enable_for_new_chat

    await enable_for_new_chat(user_id, session_id)
    try:
        await attach_default(user_id, session_id)
    except Exception as error:
        logger.warning("新しい会話に既定の LoreBook を紐付けできませんでした (%s)", type(error).__name__)
    try:
        from ...services.character_engine.chats import init_scene

        # readCharacterSceneDefaults: the first character's enabled card scene defaults.
        await init_scene(user_id, session_id)
    except Exception as error:
        logger.warning("新しい会話に場面の既定値を設定できませんでした (%s)", type(error).__name__)
