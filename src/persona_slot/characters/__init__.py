"""キャラクター（個人版の会話の担当）。``src.persona_slot`` に ``PERSONA`` として登録する。

読み込みは軽く保つ。各メソッドで必要なモジュールを読み込む。
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import nullcontext
from typing import Any

from .. import Persona

logger = logging.getLogger(__name__)


class CharacterPersona(Persona):
    noun = "キャラクター"

    # ── 担当の情報 ──

    def fetch_record(self, name: str) -> dict[str, Any] | None:
        from ...services.character_service import (
            CharacterNotFoundError,
            _run_sync,
            get_character_for_prompt,
        )

        try:
            return _run_sync(get_character_for_prompt(name))
        except CharacterNotFoundError:
            return None

    async def fetch_record_async(self, name: str) -> dict[str, Any] | None:
        from ...services.character_service import CharacterNotFoundError, get_character_for_prompt

        try:
            return await get_character_for_prompt(name)
        except CharacterNotFoundError:
            return None

    def list_records(self) -> list[dict[str, Any]]:
        from ...services.character_service import _run_sync, list_characters

        return _run_sync(list_characters(enabled_only=True))

    def switch_manager(self) -> Any:
        from ...tools.keyword.character_manager import get_character_manager

        return get_character_manager()

    def keyword_detectors(self, keyword_config: Mapping[str, Any], config: Any) -> list[Any]:
        from ...tools.keyword.detectors.character_switch_detector import CharacterSwitchDetector

        enabled = keyword_config.get("character_switch", {}).get("enabled", True)
        return [CharacterSwitchDetector(enabled=enabled, config=config)] if enabled else []

    def agent_tools(self, config: Any) -> list[Any]:
        from ...services.character_service import build_character_agent_tools

        return build_character_agent_tools(config)

    async def knowledge_entries(self, name: str, recent_text: str) -> list[dict[str, Any]]:
        from ...services.worldbook_service import get_matching_entries

        return await get_matching_entries(name, recent_text)

    # ── 指示文 ──

    def instructions(self, character_config, db_record, rp_settings, scene_state) -> str | None:
        if not isinstance(db_record, Mapping) or db_record.get("character_type", "assistant") != "roleplay":
            return None
        from .prompts import _build_roleplay_prompt

        return _build_roleplay_prompt(
            character_config,
            character_config.get("_db_character", {}),
            rp_settings=rp_settings,
            scene_state=scene_state,
        )

    def scene_direction(self) -> str:
        from .prompts import roleplay_scene_direction

        return roleplay_scene_direction()

    def custom_instructions_allowed(self, db_record: Any) -> bool:
        if not isinstance(db_record, Mapping):
            return True
        return db_record.get("character_type", "assistant") != "roleplay"

    def intro(self, db_record: Any, display_name: str) -> str | None:
        if not isinstance(db_record, Mapping) or not db_record.get("shared_character_id"):
            return None
        text = f"あなたは「{db_record.get('name', display_name)}」です。"
        for label, key in (("キャラクター設定", "description"),
                           ("性格", "personality_summary"),
                           ("口調", "tone"), ("会話例", "example_messages")):
            value = db_record.get(key, "")
            if value:
                text += f"\n## {label}\n{value}"
        return text

    async def load_scene_state(self, session_id: str) -> dict[str, Any] | None:
        from ...services.scene_state_service import load_session_scene_state

        return await load_session_scene_state(session_id)

    # ── 応答の生成 ──

    async def prepare_turn(self, session_id, user_id, name, exclude_message_id, *, client, images) -> Any:
        from ...services.character_engine.service import prepare_turn

        return await prepare_turn(
            session_id, user_id, name, exclude_message_id, client=client, images=images,
        )

    def speaker_scope(self, turn: Any) -> Any:
        if turn is None:
            return nullcontext()
        from ...services.character_engine.provider import speaker_response

        return speaker_response(turn)

    async def finish_turn(self, turn: Any, reply_id: Any, config: Any) -> None:
        from ...services.character_engine.service import finish_turn

        await finish_turn(turn, reply_id, config)

    def public_reply_metadata(self, metadata: dict[str, Any]) -> dict[str, Any]:
        from ...services.character_engine.provider import public_reply_metadata

        return public_reply_metadata(metadata)

    def owns_reply(self, turn: Any) -> bool:
        """Vellium の発話中は、生成の失敗を履歴へ残さない（再生成で同じ発話をやり直せる）。"""
        return turn is not None and getattr(turn, "engine", None) == "vellium"

    def private_window(self) -> Any:
        from ...services.character_engine.provider import current_window

        return current_window()

    async def respond_in_window(self, client: Any, window: Any, user_input: str, **options: Any) -> str:
        from .generation import respond_in_window

        return await respond_in_window(client, window, user_input, **options)

    async def explicit_completion(
        self, client: Any, window: Any, user_input: str, image_data: Any, *, stream_callback: Any = None,
    ) -> str:
        from .generation import explicit_completion

        return await explicit_completion(
            client, window, user_input, image_data, stream_callback=stream_callback,
        )

    def finalize_response(self, client: Any, response: str, stream_callback: Any, user_text: str = "") -> str:
        from .generation import finalize_response

        return finalize_response(client, response, stream_callback, user_text)

    def schedule_response_media(self, client: Any, response: str, *, stream_callback: Any = None) -> str:
        from .generation import schedule_response_media

        return schedule_response_media(client, response, stream_callback=stream_callback)

    async def attach_response_media(
        self, client, response, *, message_id, stream_callback, agent_run_id, user_text,
    ) -> str:
        from ...services.roleplay_scene_image import schedule_roleplay_scene_image_for_response

        return await schedule_roleplay_scene_image_for_response(
            client,
            response,
            message_id=message_id,
            stream_callback=stream_callback,
            agent_run_id=agent_run_id,
            user_text=user_text,
        )

    def analysis_eligible(self, config: Any, route: Mapping[str, Any]) -> bool:
        from ...services.character_engine.analysis import summarize_route_eligible

        return summarize_route_eligible(config, dict(route))

    # ── 会話の記録 ──

    async def start_conversation(self, user_id: str, session_id: Any) -> None:
        from .conversations import start_conversation

        await start_conversation(user_id, session_id)

    def fork_state_copier(self):
        from ...services.character_engine.fork import copy_for_fork

        return copy_for_fork

    async def message_deleted(self, session_id: Any) -> None:
        from ...services.character_engine.messages import message_deleted

        await message_deleted(session_id)

    async def discard_conversation(self, session_id: Any) -> None:
        from ...services.character_engine.service import discard_conversation

        await discard_conversation(session_id)

    def chat_mode_condition(self, mode: str) -> Any:
        from .conversations import chat_mode_condition

        return chat_mode_condition(mode)

    async def settle_delegation(self, request_id, *, card_id, owner, config, broadcast) -> None:
        from ...services.character_engine.reaction import schedule

        schedule(request_id, card_id=card_id, owner=owner, config=config, broadcast=broadcast)

    async def add_group_members(self, repo: Any, session_id: str, names: list[str]) -> list[dict[str, Any]]:
        from .group import add_group_members

        return await add_group_members(repo, session_id, names)

    async def group_responses(self, **request: Any):
        from .group import group_responses

        return await group_responses(**request)

    # ── 画面の API ──

    def register_api(self, app: Any, server: Any) -> None:
        from ...api.character_chat_routes import register_character_chat_routes
        from ...api.character_engine_routes import register_character_engine_routes
        from ...api.character_lorebook_routes import register_character_lorebook_routes
        from ...api.companion_routes import register_companion_routes
        from ...api.routes.web_pet_routes import register_web_pet_routes

        register_character_engine_routes(app, server)
        register_character_lorebook_routes(app, server)
        register_character_chat_routes(app, server)
        register_companion_routes(app, server)
        register_web_pet_routes(app, server)

    def register_config_routes(self, app: Any, server: Any, context: Any) -> None:
        from .config_routes import register

        register(app, server, context)

    def register_conversation_routes(self, router: Any, context: Any) -> None:
        from .conversation_routes import register

        register(router, context)

    def register_ecc_routes(self, router: Any, app_instance: Any, require_auth: Any) -> None:
        # 仕様上、リグの router は制作の worker と起動・終了の hook を作るため、登録時に読み込む。
        from ...api.ecc.character_rig_routes import build_character_rig_router
        from ...api.ecc.character_voice_routes import build_character_voice_router
        from ...api.ecc.characters_routes import build_characters_router
        from ...api.ecc.drama3_voice_routes import build_drama3_voice_router
        from ...api.ecc.shared_characters_routes import build_shared_characters_router
        from ...api.ecc.worldbook_routes import build_worldbook_router

        router.include_router(build_characters_router(require_auth, app_instance))
        router.include_router(build_shared_characters_router(app_instance, require_auth))
        # Keep literal /voice-assets/drama3 ahead of /voice-assets/{asset_id}.
        router.include_router(build_drama3_voice_router(app_instance, require_auth))
        router.include_router(build_character_voice_router(app_instance, require_auth))
        router.include_router(build_character_rig_router(app_instance, require_auth))
        router.include_router(build_worldbook_router(require_auth))

    async def current_name(self, server: Any, request: Any) -> str:
        from ...services.character_scope import resolve_request_character_name

        return await resolve_request_character_name(server, request)

    def take_settings_update(self, updates: dict[str, Any], user_id: str) -> Any:
        from ...api.routes.tasks.companion_settings import RoomUpdate

        return RoomUpdate.take(updates, user_id)


PERSONA = CharacterPersona()
