"""グループ会話にキャラクターを参加させ、順番に応答させる。"""
from __future__ import annotations

import logging
import random
from typing import Any

logger = logging.getLogger("src.api.group_chat_routes")


async def add_group_members(repo: Any, session_id: str, names: list[str]) -> list[dict[str, Any]]:
    """各キャラクターを参加者にし、first_message を会話へ挿入する。"""
    first_messages: list[dict[str, Any]] = []
    if not names:
        # 人だけの会話は担当の読み込みを必要としない。
        return first_messages
    try:
        from ...services.character_service import get_character_for_prompt

        for char_slug in names:
            await repo.ensure_participant(
                session_id,
                "character",
                char_slug,
                display_name=char_slug,
                role="member",
                status="joined",
                auto_respond=True,
            )
            char_data = await get_character_for_prompt(char_slug)
            if not char_data:
                continue

            first_msg_content = char_data.get("first_message", "")
            if not first_msg_content and char_data.get("alternate_greetings"):
                greetings = char_data["alternate_greetings"]
                if greetings:
                    first_msg_content = random.choice(greetings)

            if first_msg_content:
                await repo.add_message(
                    session_id=session_id,
                    role="assistant",
                    content=first_msg_content,
                    metadata={"character_name": char_slug},
                    sender_type="character",
                    sender_id=char_slug,
                    sender_display_name=char_data.get("name", char_slug),
                )
                first_messages.append(
                    {
                        "character_slug": char_slug,
                        "character_name": char_data.get("name", char_slug),
                        "content": first_msg_content,
                    }
                )
    except Exception as e:
        logger.warning(f"first_message の取得に失敗: {e}")
    return first_messages


async def group_responses(
    *,
    config: Any,
    names: list[str],
    session_context: Any,
    response_model: Any,
    user_id: str | None,
    session_id: str,
    project_id: str | None,
    user_message: str,
    strategy: str,
    source_message_id: str,
):
    """応答の一覧と、保存した発言の ID を渡して呼ぶ後処理を返す。"""
    from ...llm.group_chat_manager import GroupChatManager, resolve_group_chat_route

    # Characters answer with the model selected for this turn, or
    # for this chat, unless they carry a provider/model of their own.
    chat_route, chat_route_source = resolve_group_chat_route(session_context, response_model)
    manager = GroupChatManager(
        config=config,
        character_slugs=names,
        chat_route=chat_route,
        chat_route_source=chat_route_source,
        user_id=user_id,
        session_id=session_id,
        project_id=project_id,
    )
    responses = await manager.generate_responses(
        user_message=user_message,
        history=[],  # Per-speaker history is selected from witnessed originals.
        strategy=strategy,
        source_message_id=source_message_id,
    )

    async def finish(saved: list) -> None:
        from ...services.character_engine.service import finish_group

        await finish_group(manager, saved, config)

    return responses, finish
