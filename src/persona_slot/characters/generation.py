"""LLM クライアントの生成経路のうち、キャラクターの発話だけに必要な処理。"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from ...llm.conversation_context import PromptMessages
from ...llm.native_runtime import AgentDefinition as Agent

logger = logging.getLogger("src.llm.cli_llm_client")


async def respond_in_window(
    client: Any,
    window: Any,
    user_input: str,
    *,
    image_data: Any = None,
    stream_callback: Any = None,
    generation_policy: Any = None,
) -> str:
    """発話者だけが見た履歴の窓で、ツールの呼び出しを含めて 1 回分を生成する。"""
    from ...services.character_engine.tools import respond

    speaker_messages = client._add_image_to_prompt_messages(
        window.messages(user_input), image_data,
    )
    character_tools = window.tools
    # A tool pass may contain a call; stream only a tool-free response.
    speaker_stream = (
        stream_callback
        if character_tools is None or not character_tools.active
        else None
    )

    async def speak(system, extra):
        # The SDK agent itself never receives a tool. Vellium
        # character calls are parsed from text by the native host.
        speaker = Agent(
            name=window.name,
            instructions=system,
            tools=[],
            model=client.model_name,
            model_settings=client.agent.model_settings,
        )
        return await client._run_once_with_agent(
            speaker,
            PromptMessages([*speaker_messages, *extra]) if extra else speaker_messages,
            speaker_stream,
            generation_policy=generation_policy,
            tool_free=True,
        )

    return await respond(
        character_tools,
        client.config,
        await window.instructions(client),
        speak,
    )


async def explicit_completion(
    client: Any,
    window: Any,
    user_input: str,
    image_data: Any,
    *,
    stream_callback: Any = None,
) -> str:
    """エンジンの返答後処理を通らない経路（明示した接続先）で 1 回分を生成する。"""
    from ...services.agent_run_service import get_current_agent_run_id
    from ...services.character_engine import provider
    from ...services.roleplay_scene_image import (
        schedule_speaker_reply_scene_image,
        strip_scene_description_markers,
    )

    # 前のターンの message ID で返答が保存されないよう先に空にする。
    client.current_assistant_message_id = None
    response = await provider.explicit_completion(client, window, user_input, image_data)
    # エンジンの返答後処理を通らない経路なので、場面指示はここで処理する。
    if window.reaction:
        # 反応の返答は別の message ID で投稿されるため、画像は付けず指示タグだけ除く。
        return strip_scene_description_markers(response) or response
    return await schedule_speaker_reply_scene_image(
        client,
        response,
        session_id=window.session,
        character_name=window.slug,
        owner_user_id=window.owner,
        user_text=window.current or user_input,
        stream_callback=stream_callback,
        agent_run_id=get_current_agent_run_id(),
    )


def finalize_response(client: Any, response: str, stream_callback: Any, user_text: str = "") -> str:
    """Turn the character prompt's SCENE_DESCRIPTION / SCENE_STATE markers into state updates & images.

    The markers are always removed; the character's own settings decide
    whether an image is generated. The image is generated in the background
    and attached to this reply later, so the text is not delayed.
    """
    from ...services.roleplay_scene_image import (
        _should_track_scene_state_for_client,
        extract_scene_description,
        schedule_roleplay_scene_image_sync,
        strip_scene_description_markers,
    )

    if not extract_scene_description(response) and not _should_track_scene_state_for_client(
        client, response
    ):
        return response
    client.current_assistant_message_id = str(uuid.uuid4())
    try:
        return schedule_roleplay_scene_image_sync(
            client,
            response,
            message_id=client.current_assistant_message_id,
            stream_callback=stream_callback,
            user_text=user_text,
            loop=getattr(client, "_reply_event_loop", None),
        )
    except Exception:
        logger.warning("[CLILLMClient] Roleplay scene image failed", exc_info=True)
        return strip_scene_description_markers(response) or response


def schedule_response_media(client: Any, response_text: str, *, stream_callback: Any = None) -> str:
    """応答に SCENE_DESCRIPTION があれば本文を即返し、画像生成を裏で開始する。"""
    from ...services.agent_run_service import get_current_agent_run_id
    from ...services.roleplay_scene_image import schedule_roleplay_scene_image_sync

    existing = getattr(client, "current_assistant_message_id", None)
    if not existing:
        client.current_assistant_message_id = str(uuid.uuid4())
    assistant_message_id = client.current_assistant_message_id

    try:
        result = schedule_roleplay_scene_image_sync(
            client,
            response_text,
            message_id=assistant_message_id,
            history=list(client.conversation_history),
            stream_callback=stream_callback,
            agent_run_id=get_current_agent_run_id(),
        )
    except Exception:
        print("[GeminiLLMClient] Roleplay 画像生成のスケジュールに失敗したため本文のみ返します")
        return response_text
    if isinstance(result, str) and result.strip():
        return result
    return response_text
