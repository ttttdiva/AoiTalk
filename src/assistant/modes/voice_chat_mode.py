"""
Voice chat mode for AoiTalk Voice Assistant Framework
"""

import asyncio
import copy
import inspect
import time
import platform
import logging
from typing import Any, Dict, Optional
from ..base import BaseAssistant
from ..voice_handler import VoiceHandler
from ..response_handler import ResponseHandler
from ..chat_turn_persistence import (
    ChatTurnPersistence,
    apply_turn_user_context_to_client,
    reset_turn_generation_metadata,
    restore_turn_user_context_on_client,
    without_cached_generation_metadata,
)
from ..chat_attachment_utils import (
    build_message_with_attachment_context,
    sanitize_chat_attachments,
)
from ..conversation_title_events import maybe_generate_and_broadcast_session_title
from ..post_response_work import (
    schedule_after_visible_response,
    schedule_deferred_session_index,
)
from ..response_model_cache import (
    begin_response_model_use,
    cached_response_model_client,
    current_response_model_cache_session,
    end_response_model_use,
    remember_response_model_client,
    response_model_cache_key,
    response_model_cache_session,
    retire_response_model_session,
    wrap_response_model_title_work,
)
from ...llm.generation_policy import generation_policy_for_profile
from ...llm.generation_error import empty_response_failure
from ...services.agent_run_service import (
    redact_sensitive_chat_metadata,
    reset_current_agent_run_id,
    set_current_agent_run_id,
)
from ...services.turn_context import (
    override_turn_context,
    get_turn_context,
    reset_turn_context,
    set_turn_context,
)
from src.persona_slot import switch_manager as get_character_manager
from src.utils.logging_config import FILE_ONLY_LOG_EXTRA


logger = logging.getLogger(__name__)


class VoiceChatMode(BaseAssistant):
    """Voice chat mode assistant - voice recognition + web chat interface"""
    
    def __init__(self, config):
        """Initialize voice chat mode assistant"""
        super().__init__(config, 'voice_chat')
        
        # Initialize placeholders - actual initialization happens in _initialize_mode_specific
        self.recorder = None
        self.recognizer = None
        self.player = None
        self.tts_manager = None
        self.voice_handler = None
        self.response_handler = None
        
        # Web interface
        self.web_interface: Optional[object] = None
        
        # Running flag as mutable reference for voice handler
        self._running_flag = [False]

        # Pending engine switch flag
        self._pending_engine_switch = None
        self._chat_turn_lock = asyncio.Lock()
        self._chat_turn_persistence: Optional[ChatTurnPersistence] = None
        self._response_model_clients: dict[tuple[str, ...], Any] = {}

        # Register TTS character switch callback
        self._register_tts_character_switch_callback()

    def _response_model_identity(
        self, response_model: Optional[Dict[str, str]]
    ) -> Optional[tuple[str, str]]:
        if not isinstance(response_model, dict):
            return None
        provider = str(response_model.get("provider") or "").strip()
        model = str(response_model.get("model") or "").strip()
        if not provider or not model:
            return None
        return provider, model

    def _provider_model_config_keys(self, provider: str) -> tuple[str, ...]:
        return {
            "codex-cli": ("codex_cli.model",),
            "claude-cli": ("claude_cli.model",),
            "antigravity-cli": ("antigravity_cli.model",),
            "grok-cli": ("grok_cli.model",),
            "ollama": ("ollama_model", "ollama.model"),
            "sglang": ("sglang_model", "sglang.model"),
            "openai_compatible_local": ("openai_compatible_local.model",),
        }.get(provider, (f"{provider}.model",))

    def _clone_config_for_response_model(self, provider: str, model: str):
        from ...llm.manager import TargetConfig
        cloned = TargetConfig(self.config, {})
        cloned.set("llm_provider", provider)
        cloned.set("llm_model", model)
        cloned.set("response_model_selection_active", True)
        for key in self._provider_model_config_keys(provider):
            cloned.set(key, model)
        return cloned

    def _active_client_matches_response_model(
        self,
        llm_client: Any,
        provider: str,
        model: str,
    ) -> bool:
        current_provider = str(
            getattr(llm_client, "provider_label", None)
            or self.config.get("llm_provider", "")
        ).strip()
        current_model = str(
            getattr(llm_client, "model_name", None)
            or self.config.get("llm_model", "")
        ).strip()
        return current_provider == provider and current_model == model

    def _get_response_model_client(
        self,
        response_model: Optional[Dict[str, str]],
        base_llm_client: Any,
    ):
        identity = self._response_model_identity(response_model)
        if identity is None:
            return base_llm_client

        provider, model = identity
        effort = response_model.get("reasoning_effort") if response_model else None
        # An explicit turn effort must not reuse/mutate the shared active client.
        session_id = current_response_model_cache_session()
        from ...llm.route_billing import apply_route_billing, paid_send_permitted
        from ...services.free_team_service import openai_billing_mode
        route = dict(response_model or {})
        route["provider"] = provider
        if effort is None and base_llm_client and self._active_client_matches_response_model(
            base_llm_client, provider, model
        ):
            active_config = getattr(base_llm_client, "config", self.config)
            active_paid = paid_send_permitted(active_config, provider, model)
            openai_paid = provider == "openai" and openai_billing_mode(active_config, model) == "paid"
            if (not active_paid and not openai_paid) or (route.get("billing") == "paid" and active_paid):
                return base_llm_client
        cache_key = (*response_model_cache_key(session_id, provider, model, effort),
                     "billing:paid" if route.get("billing") == "paid" else "billing:free")

        cached = cached_response_model_client(self, cache_key)
        if cached is not None:
            return cached

        from ...llm.manager import create_llm_client

        config = self._clone_config_for_response_model(provider, model)
        if effort is not None:
            from ...llm.response_model_effort import apply_response_model_effort

            effort = apply_response_model_effort(config, provider, model, effort)
        client = create_llm_client(apply_route_billing(config, route))
        if effort is not None and hasattr(client, "set_llm_mode"):
            client.set_llm_mode(effort)
        personality = self.character_config.get("personality", {})
        system_prompt = personality.get(
            "details",
            "あなたは親切なAIアシスタントです。",
        )
        if hasattr(client, "set_system_prompt"):
            client.set_system_prompt(system_prompt)
        remember_response_model_client(
            self,
            cache_key,
            client,
            session_id=session_id,
        )
        return client

    async def retire_response_model_session(self, session_id: str) -> dict[str, int]:
        """Retire only cached response-model clients owned by one session."""

        return await retire_response_model_session(self, session_id)

    def _get_chat_turn_persistence(self, llm_client=None) -> ChatTurnPersistence:
        memory_manager = getattr(llm_client, "memory_manager", None)
        if (
            self._chat_turn_persistence is None
            or (memory_manager is not None and self._chat_turn_persistence.memory_manager is not memory_manager)
        ):
            self._chat_turn_persistence = ChatTurnPersistence(memory_manager)
        return self._chat_turn_persistence

    def _get_chat_turn_metadata(
        self,
        llm_client=None,
        image_data=None,
        attachments=None,
        client_message_id=None,
        include_generation_metrics: bool = False,
        media_recognition_metadata=None,
        command_capabilities=None,
    ) -> dict:
        metadata = {}
        if llm_client and hasattr(llm_client, "_get_memory_metadata"):
            try:
                metadata.update(llm_client._get_memory_metadata() or {})
            except Exception:
                pass
        if (
            include_generation_metrics
            and llm_client
            and hasattr(llm_client, "get_generation_metadata")
        ):
            try:
                metadata.update(llm_client.get_generation_metadata() or {})
            except Exception:
                pass
        sanitized_attachments = sanitize_chat_attachments(
            attachments,
            include_binary=False,
        )
        if client_message_id:
            metadata["client_message_id"] = client_message_id
        if sanitized_attachments:
            metadata["attachments"] = sanitized_attachments
        if media_recognition_metadata:
            metadata["media_recognition"] = list(media_recognition_metadata)
        if command_capabilities:
            metadata["command_capabilities"] = list(command_capabilities)
        if image_data:
            image_items = []
            if isinstance(image_data, dict) and isinstance(image_data.get("images"), list):
                image_items = [item for item in image_data.get("images") if isinstance(item, dict)]
            elif isinstance(image_data, dict):
                image_items = [image_data]
            first_image = image_items[0] if image_items else {}
            metadata.update(
                {
                    "has_image": True,
                    "image_count": len(image_items),
                    "image_mime_type": first_image.get("mimeType"),
                    "image_name": first_image.get("name"),
                }
            )
        if not include_generation_metrics:
            metadata = without_cached_generation_metadata(metadata)
        return redact_sensitive_chat_metadata(metadata)

    async def _broadcast_conversation_persisted(
        self,
        *,
        session_id: Optional[str],
        role: str,
        message_id: Optional[str] = None,
        agent_run_id: Optional[str] = None,
        created_at: Any = None,
        client_message_id: Optional[str] = None,
    ) -> None:
        from ...utils.datetime_utils import utc_isoformat

        if not self.web_interface or not session_id or not message_id:
            return
        persisted_at = utc_isoformat(created_at)
        broadcaster = getattr(self.web_interface, "broadcast_stream_event", None)
        if not broadcaster:
            return
        result = broadcaster(
            "conversation_persisted",
            {
                "session_id": session_id,
                "role": role,
                "message_id": message_id,
                "created_at": persisted_at,
                "client_message_id": client_message_id,
                "agent_run_id": agent_run_id,
            },
        )
        if inspect.isawaitable(result):
            await result

    def _register_tts_character_switch_callback(self):
        """Register callback for TTS character switching"""
        manager = get_character_manager()
        manager.register_callback(self._on_tts_character_switch)
        
    def _on_tts_character_switch(self, character_name: str, yaml_filename: str):
        """Handle TTS character switch event
        
        Args:
            character_name: New character name
            yaml_filename: YAML filename (without extension)
        """
        print(f"[VoiceChatMode] TTSキャラクター切り替え: {character_name}")
        
        # Reload character configuration
        new_config = self.config.get_character_config(character_name)
        if not new_config:
            print(f"[VoiceChatMode] キャラクター設定が見つかりません: {character_name}")
            return
            
        # Update current character info
        self.character_name = character_name
        self.character_config = new_config
        
        # Register character in TTS manager
        self.tts_manager.register_character(character_name, new_config)
        
        # Switch TTS engine if needed
        voice_config = new_config.get('voice', {})
        preferred_engine = voice_config.get('engine', 'voicevox')
        current_engine = self.tts_manager.current_engine
        
        if preferred_engine != current_engine:
            print(f"[VoiceChatMode] TTSエンジン切り替え: {current_engine} -> {preferred_engine}")
            # Set flag to reinitialize engine on next synthesis
            self._pending_engine_switch = preferred_engine
            
            # Check if the engine is already initialized
            if self._pending_engine_switch in self.tts_manager.engines:
                # Just switch to existing engine immediately
                self.tts_manager.set_engine(self._pending_engine_switch)
                print(f"[VoiceChatMode] 既存の{self._pending_engine_switch}エンジンに切り替えました")
                self.tts_manager.prepare_character_voice(character_name)
                self._pending_engine_switch = None
            else:
                # Keep the flag set - it will be handled in _synthesize_with_engine_check
                print(f"[VoiceChatMode] エンジン切り替えフラグを設定: {self._pending_engine_switch}")
        elif preferred_engine == 'voiceroid' and current_engine == 'voiceroid':
            # Force reinitialization to avoid sticking to previous speaker
            print("[VoiceChatMode] VOICEROIDエンジンを再初期化します")
            existing_engine = self.tts_manager.engines.pop('voiceroid', None)
            if existing_engine and hasattr(existing_engine, 'cleanup'):
                try:
                    existing_engine.cleanup()
                except Exception as e:
                    print(f"[VoiceChatMode] VOICEROID cleanup error: {e}")
            self.tts_manager.current_engine = None
            self._pending_engine_switch = 'voiceroid'
        else:
            self._pending_engine_switch = None
            if preferred_engine == 'voiceroid':
                self.tts_manager.prepare_character_voice(character_name)
        
        # Update ResponseHandler's character name
        if hasattr(self, 'response_handler') and self.response_handler:
            self.response_handler.character_name = character_name
        
    async def _initialize_mode_specific(self) -> bool:
        """Initialize voice chat mode specific components"""
        # Initialize audio components
        from src.audio.recorder import AudioRecorder
        from src.audio.manager import SpeechRecognitionManager
        from src.audio.player import AudioPlayer
        from src.tts.manager import TTSManager
        
        self.recorder = AudioRecorder(device_index=self.config.device_index)
        
        # Initialize speech recognition manager
        speech_config = self.config.get('speech_recognition', {})
        engine_name = speech_config.get('current_engine', 'whisper')
        self.recognizer = SpeechRecognitionManager(engine_name, speech_config)
        
        self.player = AudioPlayer()
        self.tts_manager = TTSManager(getattr(self.config, "config", None))
        
        # Initialize handlers
        self.voice_handler = VoiceHandler(self.config, self.recognizer, self.player)
        self.response_handler = ResponseHandler(
            self.llm_client,
            self.tts_manager,
            self.player,
            character_name=self.character_name,
            voice_chat_mode=self
        )
        
        # Initialize TTS engine based on character preference
        voice_config = self.character_config.get('voice', {})
        preferred_engine = voice_config.get('engine', 'voicevox')
        
        logger.info("TTSエンジン: %s", preferred_engine, extra=FILE_ONLY_LOG_EXTRA)
        
        # Initialize TTS engine
        engine_initialized = await self._initialize_tts_engine(preferred_engine, self.character_config)
        
        # Setup voice callback
        self.voice_handler.set_audio_callback(self._handle_voice_input)
        
        # Initialize GUI
        self._initialize_gui()
        
        return engine_initialized
    
    async def _initialize_tts_engine(self, preferred_engine: str, character_config: dict) -> bool:
        """Initialize TTS engine"""
        from ...tts.engine_bootstrap import initialize_tts_engine

        return await initialize_tts_engine(
            self.tts_manager,
            config=self.config,
            preferred_engine=preferred_engine,
            character_config=character_config,
        )
        
    def _initialize_gui(self):
        """Initialize GUI components (placeholder for now)"""
        # GUI initialization will be handled in run() method
        pass
        
    async def run(self):
        """Run voice chat mode"""
        # Initialize
        if not await self.initialize():
            return
            
        # Set running flag for voice handler
        self._running_flag[0] = True
        self.running = True
        
        # Get greeting
        personality = self.character_config.get('personality', {})
        greeting = personality.get('greeting', 'こんにちは！')
        
        print(f"\n🎤💬 音声&チャットモード開始（Webベース）")
        print(f"{self.character_name}: {greeting}")
        
        # Initialize web interface
        web_host, web_port, auto_open = self._get_web_interface_settings()
        server_url = self._start_web_interface(
            self._process_user_message_web,
            host=web_host,
            port=web_port,
            auto_open_browser=auto_open
        )
        if not server_url:
            return

        logger.info(
            "Webチャットインターフェースを開始しました: %s",
            server_url,
            extra=FILE_ONLY_LOG_EXTRA,
        )

        # Show device info
        print("\n利用可能な音声デバイス:")
        for device in self.recorder.list_devices():
            mark = ">" if device['index'] == self.config.device_index else " "
            print(f"{mark} [{device['index']}] {device['name']}")
            
        # Show speech recognition engine info
        engine_info = self.recognizer.get_engine_info()
        print(f"\n🎤 音声認識エンジン: {engine_info.get('engine', 'unknown')}")
        print(f"📊 モデル: {engine_info.get('model', 'unknown')}")
        print(f"🌏 言語: {engine_info.get('language', 'unknown')}")
        
        # Show info on web interface
        self.web_interface.add_system_message(f"🎤 音声認識: {engine_info.get('engine', 'unknown')} ({engine_info.get('model', 'unknown')})")
        
        # Set voice recognition ready state
        self.web_interface.set_voice_recognition_ready(True)
        
        # Set transcription callback for immediate UI updates
        async def transcription_callback(text: str):
            """Callback hook kept for voice handler compatibility."""
            return
                
        self.voice_handler.set_transcription_callback(transcription_callback)
        
        # Start voice recognition
        print("\n🎤💬 音声認識とWebチャット対話モード")
        print("💡 マイクに話しかけるかWebブラウザでチャットしてください！")
        print("⚠️  終了するには Ctrl+C を押してください")
        
        # Set RMS callback for web interface
        def rms_callback(rms_value):
            if self.web_interface and self._running_flag[0]:
                self.web_interface.update_rms(rms_value)
        
        # Set recording state callback
        original_process_audio_chunk = self.voice_handler._process_audio_chunk
        def enhanced_process_audio_chunk(audio_data, rms, current_segment, voice_detected, 
                                        silence_start, pre_voice_buffer, voice_start_time,
                                        voice_threshold, silence_threshold, silence_duration, CHUNK, RATE):
            
            # Call original method
            result = original_process_audio_chunk(audio_data, rms, current_segment, voice_detected, 
                                                 silence_start, pre_voice_buffer, voice_start_time,
                                                 voice_threshold, silence_threshold, silence_duration, CHUNK, RATE)
            
            # Check if recording state changed
            new_voice_detected = result[0]
            if new_voice_detected != voice_detected:
                if self.web_interface and self._running_flag[0]:
                    self.web_interface.set_recording_state(new_voice_detected)
            
            return result
        
        # Replace the method
        self.voice_handler._process_audio_chunk = enhanced_process_audio_chunk
        
        self.voice_handler.start_recording(rms_callback=rms_callback)
        
        # Wait for recording thread to start and noise calibration to complete
        print("\n🎤 ノイズレベル測定中...")
        await asyncio.sleep(3.5)  # 3秒の計測 + 0.5秒の余裕
        
        # Display greeting in web interface
        if self.web_interface:
            self.web_interface.add_assistant_message(greeting)
        
        # Synthesize and play greeting after noise calibration
        print(f"\n{self.character_name}: {greeting}")
        await self._play_greeting(greeting)
        
        # Start audio processing
        asyncio.create_task(self.voice_handler.process_audio_queue(self._running_flag))
        
        # Main loop - handle voice processing and web interface
        try:
            while self.running:
                await asyncio.sleep(0.1)
        except KeyboardInterrupt:
            print("\n🛑 終了シグナルを受信しました")
        finally:
            self._running_flag[0] = False
            await self.cleanup()
        
    async def _synthesize_with_engine_check(self, text: str) -> Optional[bytes]:
        """Synthesize audio with pending engine switch check
        
        Args:
            text: Text to synthesize
            
        Returns:
            Audio data or None
        """
        print(f"[VoiceChatMode] _synthesize_with_engine_check called: text='{text}', pending_engine={self._pending_engine_switch}")
        
        # Check if engine switch is pending
        if self._pending_engine_switch:
            print(f"[VoiceChatMode] エンジン切り替えが保留中: {self._pending_engine_switch}")
            # Check if the engine is already registered
            if self._pending_engine_switch in self.tts_manager.engines:
                # Just switch to existing engine
                print(f"[VoiceChatMode] 既存のエンジンに切り替え: {self._pending_engine_switch}")
                self.tts_manager.set_engine(self._pending_engine_switch)
            else:
                # Initialize new engine with new character config
                print(f"[VoiceChatMode] 新しいエンジンを初期化: {self._pending_engine_switch}")
                result = await self._initialize_tts_engine(self._pending_engine_switch, self.character_config)
                print(f"[VoiceChatMode] エンジン初期化結果: {result}")
            
            # Clear pending flag
            self._pending_engine_switch = None
        
        # Synthesize audio
        try:
            print(f"[VoiceChatMode] 音声合成を実行: engine={self.tts_manager.current_engine}, character={self.character_name}")
            audio_data = await self.tts_manager.synthesize(
                text,
                character_name=self.character_name
            )
            if audio_data:
                print(f"[VoiceChatMode] 音声合成成功: {len(audio_data)} bytes")
            else:
                print("[VoiceChatMode] 音声合成結果がNoneです")
            return audio_data
        except Exception as e:
            print(f"[VoiceChatMode] 音声合成エラー: {type(e).__name__}: {e}")
            import traceback
            traceback.print_exc()
            return None
    
    async def _play_greeting(self, greeting: str):
        """Play greeting audio"""
        greeting_audio = await self._synthesize_with_engine_check(greeting)
        if greeting_audio:
            self.voice_handler.is_speaking = True
            self.voice_handler.playback_started_time = time.time()
            self.player.play(greeting_audio)
            self.voice_handler.is_speaking = False
            self.voice_handler.playback_finished_time = time.time()
    
    async def _handle_voice_input(self, text: str, audio_type: str):
        """Handle voice input from voice handler"""
        # 音声合成のみの場合（キャラクター切り替え時のgoodbye/greeting）
        if audio_type == 'voice_synthesis':
            # 辞書形式の場合（キーワード応答）
            if isinstance(text, dict) and text.get('type') == 'keyword_response':
                user_text = text.get('user_text', '')
                assistant_text = text.get('assistant_text', '')
                
                # ユーザー入力をWebUIに表示
                if user_text and self.web_interface:
                    self.web_interface.add_user_message(user_text)
                
                # アシスタントの応答を処理
                if assistant_text and self.tts_manager and self.player:
                    print(f"{self.character_name}: {assistant_text}")
                    
                    # WebUIにもメッセージを送信
                    if self.web_interface:
                        self.web_interface.add_assistant_message(assistant_text)
                    
                    # 音声合成
                    audio_data = await self._synthesize_with_engine_check(assistant_text)
                    
                    if audio_data:
                        # 音声再生
                        self.player.play(audio_data)
            # 文字列の場合（従来の処理）
            elif isinstance(text, str) and text:
                if self.tts_manager and self.player:
                    print(f"{self.character_name}: {text}")
                    
                    # WebUIにもメッセージを送信
                    if self.web_interface:
                        self.web_interface.add_assistant_message(text)
                    
                    # 音声合成
                    audio_data = await self._synthesize_with_engine_check(text)
                    
                    if audio_data:
                        # 音声再生
                        self.player.play(audio_data)
            return
        
        # 通常の音声入力処理
        if isinstance(text, str) and text and self.web_interface:
            dispatch_voice_message = getattr(
                self.web_interface,
                "dispatch_voice_message",
                None,
            )
            if callable(dispatch_voice_message) and dispatch_voice_message(text):
                return

        # Voice input should be displayed in UI even if transcription_callback was not called
        # This ensures voice input is always logged properly
        if isinstance(text, str) and text and self.web_interface:
            # Add user message to WebUI if not already added by transcription_callback
            # The web interface should handle duplicate prevention internally
            self.web_interface.add_user_message(text)
        
        # Process with response handler and get the response
        response = await self.response_handler.handle_new_input(text, audio_type)
        
        # Send response to web interface
        if response and self.web_interface:
            self.web_interface.add_assistant_message(response)
    
    async def _process_user_message_web(
        self,
        message: str,
        persist_content=None,
        image_data=None,
        session_id=None,
        project_id=None,
        generation_profile=None,
        planning_policy=None,
        include_project_context=False,
        edit_message_id=None,
        response_model=None,
        client_message_id=None,
        attachments=None,
        attachment_context=None,
        skip_user_persistence=False,
        persisted_user_message_id=None,
        agent_run_id=None,
        assistant_sender_type=None,
        assistant_sender_id=None,
        assistant_sender_display_name=None,
        sender_user_id=None,
        sender_display_name=None,
        response_started_at_monotonic=None,
        command_capabilities=None,
        tools_required=None,
        media_recognition_metadata=None,
        docs_reference_ids=None,
        task_id=None,
        explicit_references=None,
        cloud_advisor_origin=None,
        cloud_advisor_assessment=None,
        verified_project_attachment=False,
    ):
        """Process user message from web interface

        Args:
            message: User's message text（LLM へ渡す展開済み本文）
            persist_content: DB へ保存する生入力。未指定時は message を使う。
            image_data: Optional image data dict with 'data', 'mimeType', 'name' keys
            session_id: Optional conversation session ID from frontend
        """
        # The server normally intercepts this literal command before queuing a
        # mode callback.  Keep a defense-in-depth guard for stale/legacy
        # callbacks so voice mode cannot send raw masking input to a provider.
        masking_input = (
            persist_content if isinstance(persist_content, str) else message
        )
        masking_command = None
        try:
            from ...services.masking_service import parse_masking_command

            masking_command = parse_masking_command(masking_input)
        except Exception:
            masking_command = None
        if masking_command is None:
            # Defense in depth for stale/partial workers: the exact literal
            # token must not fall through to a voice provider when the
            # canonical parser is unavailable.
            parts = (
                masking_input.strip().split(None, 1)
                if isinstance(masking_input, str)
                else []
            )
            if parts and parts[0].casefold() == "/masking":
                print(
                    "[VoiceChatMode] Masking parser unavailable; refusing provider dispatch"
                )
                return
        if masking_command is not None:
            masking_handler = getattr(
                getattr(self, "web_interface", None),
                "_execute_builtin_masking_turn",
                None,
            )
            if callable(masking_handler):
                await masking_handler(
                    {
                        "message": (
                            persist_content
                            if isinstance(persist_content, str)
                            else message
                        ),
                        "session_id": session_id,
                        "project_id": project_id,
                        "_sender_user_id": sender_user_id,
                        "_sender_display_name": sender_display_name,
                        "client_message_id": client_message_id,
                        "attachments": attachments or [],
                        "skip_user_persistence": skip_user_persistence,
                        "persisted_user_message_id": persisted_user_message_id,
                        "edit_message_id": edit_message_id,
                    },
                    masking_command,
                )
            else:
                print(
                    "[VoiceChatMode] Masking helper unavailable; refusing provider dispatch"
                )
            return
        if persist_content is None:
            persist_content = message
        agent_run_context_token = (
            set_current_agent_run_id(agent_run_id) if agent_run_id else None
        )
        incoming_turn = get_turn_context()
        turn_context_token = set_turn_context(
            user_id=sender_user_id,
            job_id=incoming_turn.job_id,
            step_id=incoming_turn.step_id,
            attempt_id=incoming_turn.attempt_id,
            strict_project_scope=incoming_turn.strict_project_scope,
            project_id=project_id,
            include_project_context=bool(include_project_context),
            memory_capture_target=get_turn_context().memory_capture_target,
            session_id=session_id,
            message_id=persisted_user_message_id,
            client_message_id=client_message_id,
            docs_reference_ids=docs_reference_ids,
            # Trust only the structured value resolved at the authenticated
            # request boundary; prompt attachment paths are not evidence.
            verified_project_attachment=bool(verified_project_attachment),
            # Task scope and explicit resource references are resolved by the
            # authenticated server boundary.  Keep them on the immutable
            # generation TurnContext; never reconstruct them from prompt IDs.
            task_id=task_id,
            explicit_references=explicit_references,
            cloud_advisor_origin=cloud_advisor_origin,
            cloud_advisor_assessment=cloud_advisor_assessment,
        )
        persisted_message_context_token = None
        agent_context_token = None
        agent_tool_scope_token = None
        agent_client_owned = False
        agent_execution_context = None
        agent_workspace_scope_token = None
        agent_run_scope_token = None
        original_handler_client = None
        pending_titles: list = []
        index_memory_manager = None
        llm_client = None
        response_model_cache_use = None
        try:
            llm_client = (
                self.response_handler.llm_client
                if hasattr(self.response_handler, "llm_client")
                else None
            )
            llm_message = build_message_with_attachment_context(
                message,
                attachment_context,
            )
            chat_persistence = self._get_chat_turn_persistence(llm_client)
            index_memory_manager = chat_persistence.memory_manager
            user_message = None
            search_tool_results: list[dict[str, Any]] = []
            if session_id and not skip_user_persistence:
                try:
                    user_message = await chat_persistence.save_user_message(
                        session_id=session_id,
                        content=persist_content,
                        metadata=self._get_chat_turn_metadata(
                            llm_client,
                            image_data,
                            attachments,
                            client_message_id,
                            media_recognition_metadata=media_recognition_metadata,
                            command_capabilities=command_capabilities,
                        ),
                        branch_from_message_id=edit_message_id,
                        sender_type="user" if sender_user_id else None,
                        sender_id=sender_user_id,
                        sender_display_name=sender_display_name,
                    )
                    if user_message is not None and getattr(user_message, "id", None):
                        # Rebind only after the server-persisted row exists;
                        # client UUIDs are never valid chat evidence.
                        persisted_message_context_token = override_turn_context(
                            message_id=str(user_message.id)
                        )
                    if user_message and agent_run_id and sender_user_id:
                        from ...services.learning_capture_router import (
                            capture_direct_websocket_learning_best_effort,
                        )

                        await capture_direct_websocket_learning_best_effort(
                            actor_id=str(sender_user_id),
                            raw_text=str(persist_content or ""),
                            session_id=str(session_id),
                            project_id=(
                                str(project_id) if project_id else None
                            ),
                            message_id=str(user_message.id),
                            agent_run_id=str(agent_run_id),
                            client_message_id=client_message_id,
                            **({"memory_capture_target": "project"} if get_turn_context().memory_capture_target == "project" else {}),
                        )
                    await self._broadcast_conversation_persisted(
                        session_id=session_id,
                        role="user",
                        message_id=str(user_message.id) if user_message else None,
                        created_at=getattr(user_message, "created_at", None),
                        client_message_id=client_message_id,
                        agent_run_id=agent_run_id,
                    )
                except Exception as e:
                    print(f"[VoiceChatMode] ユーザーメッセージ保存エラー: {e}")

            character_turn = None
            character_reply_id = None

            async def persist_assistant_reply(
                reply: Optional[str],
                *,
                include_generation_metrics: bool = True,
            ) -> None:
                if not reply or not session_id:
                    return
                async def _persist() -> None:
                    nonlocal character_reply_id
                    if agent_run_id:
                        fence_checker = getattr(
                            self.web_interface, "_is_fenced_generation_run", None
                        )
                        if callable(fence_checker) and fence_checker(
                            session_id, agent_run_id
                        ):
                            print(
                                "[VoiceChatMode] fenced late assistant persistence "
                                f"skipped: {agent_run_id}"
                            )
                            return
                    try:
                        metadata = self._get_chat_turn_metadata(
                            llm_client,
                            include_generation_metrics=include_generation_metrics,
                        )
                        if isinstance(response_started_at_monotonic, (int, float)):
                            elapsed_ms = int(
                                max(
                                    0,
                                    round(
                                        (
                                            time.monotonic()
                                            - response_started_at_monotonic
                                        )
                                        * 1000
                                    ),
                                )
                            )
                            metadata["response_elapsed_ms"] = elapsed_ms
                        if agent_run_id:
                            metadata["agent_run_id"] = agent_run_id
                        if search_tool_results:
                            metadata["tool_results"] = list(search_tool_results)
                        if character_turn is not None:
                            from ...services.character_engine.provider import public_reply_metadata

                            metadata = public_reply_metadata(metadata)
                        assistant_message = await chat_persistence.save_assistant_message(
                            session_id=session_id,
                            content=reply,
                            metadata=metadata,
                            sender_type=assistant_sender_type,
                            sender_id=assistant_sender_id,
                            sender_display_name=assistant_sender_display_name,
                            message_id=getattr(
                                llm_client, "current_assistant_message_id", None
                            ),
                        )
                        if character_turn is not None and assistant_message is not None:
                            character_reply_id = str(assistant_message.id)
                        await self._broadcast_conversation_persisted(
                            session_id=session_id,
                            role="assistant",
                            message_id=(
                                str(assistant_message.id) if assistant_message else None
                            ),
                            agent_run_id=agent_run_id,
                            created_at=getattr(assistant_message, "created_at", None),
                            client_message_id=client_message_id,
                        )
                        # 題名は画面に本文を出したあとで、このターンのモデルだけを使う。
                        if llm_client is not None:
                            pending_titles.append(
                                wrap_response_model_title_work(
                                    self,
                                    llm_client,
                                    session_id,
                                    lambda llm_client=llm_client, session_id=session_id, chat_persistence=chat_persistence: maybe_generate_and_broadcast_session_title(
                                        web_interface=self.web_interface,
                                        session_id=session_id,
                                        chat_persistence=chat_persistence,
                                        config=self.config,
                                        log_prefix="VoiceChatMode",
                                        llm_client=llm_client,
                                    ),
                                )
                            )
                    except Exception as e:
                        print(f"[VoiceChatMode] アシスタントメッセージ保存エラー: {e}")

                lock_getter = getattr(
                    self.web_interface, "_generation_persistence_lock", None
                )
                lock = (
                    lock_getter(session_id, agent_run_id)
                    if callable(lock_getter) and agent_run_id
                    else None
                )
                if lock is None:
                    await _persist()
                else:
                    async with lock:
                        await _persist()

            # Check for keywords using universal keyword detection system
            try:
                from src.tools.keyword import process_keywords, get_keyword_manager
                
                # 選択モードの状態を事前確認（デバッグ用）
                manager = get_keyword_manager()
                char_detector = manager.get_detector('character_switch')
                if char_detector and char_detector.is_in_selection_mode():
                    print(f"[WebUI] キーワード処理前: 選択モード中です (テキスト: '{message}')")
                
                keyword_result = process_keywords(message)
                if keyword_result and keyword_result.detected:
                    # メッセージが辞書形式の場合（キャラクター切り替え）
                    if isinstance(keyword_result.message, dict):
                        msg_data = keyword_result.message
                        mode = msg_data.get('mode', '')
                        
                        # 選択モードに入る時
                        if mode == 'selection_mode' and 'goodbye_reply' in msg_data:
                            # CharacterSwitchDetectorの状態を確認
                            manager = get_keyword_manager()
                            char_detector = manager.get_detector('character_switch')
                            if char_detector:
                                print(f"[WebUI] 選択モードに入ります。検出器の選択モード状態: {char_detector.is_in_selection_mode()}")
                            
                            # goodbyeReplyをWebUIに表示
                            if self.web_interface:
                                self.web_interface.add_assistant_message(
                                    msg_data['goodbye_reply'], session_id=session_id
                                )
                            await persist_assistant_reply(
                                msg_data['goodbye_reply'],
                                include_generation_metrics=False,
                            )
                            
                            # goodbyeReplyを音声で読み上げ
                            if self.tts_manager and self.player:
                                audio_data = await self._synthesize_with_engine_check(msg_data['goodbye_reply'])
                                if audio_data:
                                    self.player.play(audio_data)
                            
                            print(f"[キーワード検出] {msg_data['message']}")
                            return  # LLM処理をスキップ
                        
                        # キャラクター切り替え完了時
                        elif mode == 'character_switched' and 'greeting' in msg_data:
                            # CharacterSwitchDetectorの状態を確認
                            manager = get_keyword_manager()
                            char_detector = manager.get_detector('character_switch')
                            if char_detector:
                                print(f"[WebUI] キャラクター切り替え完了。検出器の選択モード状態: {char_detector.is_in_selection_mode()}")
                            
                            print(f"[キーワード検出] {msg_data['message']}")
                            
                            # greetingをWebUIに表示
                            if self.web_interface:
                                self.web_interface.add_assistant_message(
                                    msg_data['greeting'], session_id=session_id
                                )
                            await persist_assistant_reply(
                                msg_data['greeting'],
                                include_generation_metrics=False,
                            )
                            
                            # greetingを音声で読み上げ
                            if self.tts_manager and self.player:
                                print(f"[VoiceChatMode] グリーティング音声合成開始: '{msg_data['greeting']}'")
                                audio_data = await self._synthesize_with_engine_check(msg_data['greeting'])
                                if audio_data:
                                    print(f"[VoiceChatMode] グリーティング音声再生: {len(audio_data)} bytes")
                                    self.player.play(audio_data)
                                else:
                                    print("[VoiceChatMode] グリーティング音声合成に失敗しました")
                            
                            return  # LLM処理をスキップ
                        
                        else:
                            print(f"[キーワード検出] {msg_data.get('message', '')}")
                            # 選択モード中の「キャラクターが見つかりません」メッセージ
                            if 'message' in msg_data and self.web_interface:
                                self.web_interface.add_assistant_message(
                                    msg_data['message'], session_id=session_id
                                )
                                await persist_assistant_reply(
                                    msg_data['message'],
                                    include_generation_metrics=False,
                                )
                                
                                # 音声でも読み上げ
                                if self.tts_manager and self.player:
                                    audio_data = await self._synthesize_with_engine_check(msg_data['message'])
                                    if audio_data:
                                        self.player.play(audio_data)
                            
                            # 選択モード以外の辞書形式メッセージもLLM処理をスキップ
                            if keyword_result.bypass_llm:
                                return
                    
                    # 通常のメッセージの場合
                    elif keyword_result.message:
                        print(f"[キーワード検出] {keyword_result.message}")
                        if self.web_interface:
                            self.web_interface.add_assistant_message(
                                keyword_result.message, session_id=session_id
                            )
                        await persist_assistant_reply(
                            keyword_result.message,
                            include_generation_metrics=False,
                        )
                        
                        # 音声でも読み上げ
                        if self.tts_manager and self.player:
                            audio_data = await self._synthesize_with_engine_check(keyword_result.message)
                            if audio_data:
                                self.player.play(audio_data)
                    
                    # Skip normal processing if keyword was handled and LLM bypass is requested
                    if keyword_result.bypass_llm:
                        return
                        
            except Exception as e:
                print(f"[キーワード検出] エラー: {e}")
                # エラーが発生しても処理を続行
            
            async with self._chat_turn_lock:
                base_llm_client = (
                    self.response_handler.llm_client
                    if hasattr(self.response_handler, "llm_client")
                    else None
                )
                agent_execution = None
                if session_id and agent_run_id:
                    from ...services.agent_run_service import AgentRunService
                    from ...services.chat_execution_adapter import (
                        build_agent_chat_turn_client,
                        execution_technical_scope_kwargs,
                        resolve_chat_agent_execution,
                    )
                    from ...services.scoped_agent_work_turn import build_chat_client_with_frozen_preflight

                    agent_run_service = AgentRunService(config=getattr(self, "config", None))
                    run = await agent_run_service.get_run(str(agent_run_id))
                    if run is None:
                        raise RuntimeError("AgentRun not found for voice Chat")
                    if run is not None:
                        agent_execution = await resolve_chat_agent_execution(
                            session_id=session_id, run=run,
                            config=getattr(self, "config", None), run_id=str(agent_run_id),
                            session_route_override=response_model,
                        )
                    if agent_execution is not None:
                        human_turn = False
                        try:
                            from ...memory.conversation_repository import (
                                ConversationRepository as SessionAccessConversationRepository,
                            )
                            from ...services.human_chat_turn import verified_human_chat_turn

                            repo = chat_persistence.memory_manager.repository
                            if not callable(getattr(repo, "user_has_session_access", None)):
                                repo = SessionAccessConversationRepository()
                            source = user_message
                            if skip_user_persistence and persisted_user_message_id:
                                source = await chat_persistence.load_message(persisted_user_message_id)
                                if source is None and callable(getattr(repo, "get_message_by_id", None)):
                                    source = await repo.get_message_by_id(persisted_user_message_id)
                            human_turn = await verified_human_chat_turn(
                                incoming_turn, source, repo, run,
                                sender_user_id=sender_user_id, session_id=session_id,
                                new_message=not skip_user_persistence,
                            )
                        except Exception as exc:
                            logger.warning(
                                "Human voice chat provenance check failed (%s)",
                                type(exc).__name__,
                            )
                        agent_context_token = override_turn_context(
                            agent_id=agent_execution.agent_id,
                            agent_revision_id=agent_execution.agent_revision_id,
                            agent_execution_binding=agent_execution.binding,
                            default_chat_agent=agent_execution.default_chat_agent,
                            human_turn=human_turn,
                            agent_role=agent_execution.route.role,
                            agent_execution_config=getattr(self, "config", None),
                        )
                        from ...llm.tool_policy import set_current_agent_tool_scope
                        from ...services.agent_authority_guard import guard_agent_tool_call_sync

                        def revalidate_tool(name, args, definition):
                            return guard_agent_tool_call_sync(
                                name, args, tool_definition=definition,
                                config=getattr(self, "config", None),
                            ).allowed

                        agent_tool_scope_token = set_current_agent_tool_scope(
                            agent_execution.binding.capability_ceiling,
                            **execution_technical_scope_kwargs(agent_execution),
                            tool_ids=agent_execution.binding.tool_ids,
                            consulting_chat=agent_execution.consulting_chat,
                            delegate_policy=agent_execution.delegate_policy,
                            permission_controls_enabled=agent_execution.permission_controls_enabled,
                            revalidate=revalidate_tool,
                        )
                        from ...services.agent_authority_guard import (
                            refresh_agent_tool_scope_denials_async,
                        )

                        await refresh_agent_tool_scope_denials_async(
                            config=getattr(self, "config", None)
                        )
                        issued_scope = None
                        from ...services.pricing.providers import is_cli_provider
                        from ...security.agent_run_scope import bind_run_scope, get_current_run_scope
                        provider = str(agent_execution.route.provider)
                        model = str(agent_execution.route.model or "")
                        if is_cli_provider(agent_execution.route.provider):
                            from ...services.agent_run_scope_service import issue_interactive_agent_run_scope
                            from ...services.chat_execution_adapter import (
                                preflight_chat_agent_native_provider, persist_interactive_native_run_route,
                            )
                            await preflight_chat_agent_native_provider(
                                provider, allow_host_probe=get_current_run_scope() is None
                            )
                            await persist_interactive_native_run_route(agent_run_service, str(agent_run_id), agent_execution)
                            issued_scope = await issue_interactive_agent_run_scope(
                                run_id=str(agent_run_id), work_item_id=str(run.get("work_item_id") or ""),
                                session_id=str(session_id), agent_id=str(agent_execution.agent_id),
                                agent_revision_id=str(agent_execution.agent_revision_id),
                                binding_id=str(getattr(agent_execution.binding, "binding_id", "") or ""),
                                binding_snapshot_hash=str(getattr(agent_execution.binding, "snapshot_hash", "") or ""),
                                owner_id=str(run.get("user_id") or sender_user_id or ""), project_id=project_id,
                                provider_id=provider, model_id=model,
                                workspace_path=None,
                                db_manager=agent_run_service._get_db_manager(), config=getattr(self, "config", None),
                            )
                            agent_run_scope_token = bind_run_scope(issued_scope.scope)
                        else:
                            agent_run_scope_token = bind_run_scope(None)
                        agent_execution = await resolve_chat_agent_execution(
                            session_id=session_id, run=run,
                            config=getattr(self, "config", None), run_id=str(agent_run_id),
                            session_route_override=response_model,
                            default_chat_agent=agent_execution.default_chat_agent,
                        )
                        from ...services.chat_execution_adapter import bind_chat_agent_execution
                        pending_agent_execution_context = bind_chat_agent_execution(
                            agent_execution, user_id=sender_user_id, session_id=session_id,
                            project_id=project_id, message_id=persisted_user_message_id,
                            client_message_id=client_message_id, config=getattr(self, "config", None),
                        )
                        await pending_agent_execution_context.__aenter__()
                        agent_execution_context = pending_agent_execution_context
                        source_markers = {
                            name: (hasattr(base_llm_client, name), getattr(base_llm_client, name, None))
                            for name in ("_agent_run_id", "current_session_id", "current_project_id")
                        }
                        base_llm_client._agent_run_id = str(agent_run_id)
                        base_llm_client.current_session_id = str(session_id)
                        base_llm_client.current_project_id = project_id
                        try:
                            llm_client = await build_chat_client_with_frozen_preflight(
                                build_agent_chat_turn_client, base_llm_client,
                                getattr(self, "config", None), agent_execution,
                                session_id=str(session_id), project_id=project_id,
                                run_id=str(agent_run_id),
                            )
                        finally:
                            for name, (existed, value) in source_markers.items():
                                if existed:
                                    setattr(base_llm_client, name, value)
                                else:
                                    try:
                                        delattr(base_llm_client, name)
                                    except AttributeError:
                                        pass
                        llm_client._agent_run_id = str(agent_run_id)
                        if issued_scope is not None:
                            llm_client._agent_native_scope_proof = issued_scope
                        agent_client_owned = llm_client is not base_llm_client
                if agent_execution is None:
                    with response_model_cache_session(session_id):
                        llm_client = self._get_response_model_client(
                            response_model, base_llm_client,
                        )
                response_model_cache_use = begin_response_model_use(
                    self,
                    llm_client,
                    session_id=session_id,
                )
                reset_turn_generation_metadata(llm_client)
                original_handler_client = getattr(
                    self.response_handler,
                    "llm_client",
                    None,
                )
                if self.response_handler:
                    self.response_handler.llm_client = llm_client
                turn_user_context_snapshot = None
                session_character_name = None
                if llm_client and session_id:
                    exclude_message_id = (
                        str(user_message.id)
                        if user_message
                        else persisted_user_message_id
                    )
                    session_character_name = (
                        await chat_persistence.resolve_session_character_name(session_id)
                        if agent_execution is None or agent_execution.default_chat_agent
                        else None
                    )
                    if session_character_name and not command_capabilities:
                        from ...services.character_engine.service import prepare_turn

                        character_turn = await prepare_turn(
                            session_id, sender_user_id, session_character_name, exclude_message_id,
                            client=llm_client, images=bool(image_data),
                        )
                    prompt_history = (
                        character_turn.history if character_turn is not None
                        else await chat_persistence.load_prompt_history(
                            session_id=session_id, exclude_message_id=exclude_message_id,
                        )
                    )
                    if session_character_name:
                        current_character_name = str(
                            getattr(llm_client, "character_name", "") or ""
                        ).strip()
                        if current_character_name != session_character_name:
                            try:
                                if hasattr(llm_client, "set_character"):
                                    llm_client.set_character(session_character_name)
                                elif hasattr(llm_client, "update_character"):
                                    llm_client.update_character(session_character_name)
                                else:
                                    raise RuntimeError(
                                        "LLMクライアントがキャラクター切替に対応していません"
                                    )
                            except Exception as exc:
                                if self.response_handler:
                                    self.response_handler.llm_client = (
                                        original_handler_client
                                    )
                                raise RuntimeError(
                                    "セッションのキャラクターを適用できないため、"
                                    f"別キャラクターで応答せず処理を中断しました: "
                                    f"{session_character_name}: {exc}"
                                )
                        # LLMだけでなく、応答ハンドラとTTSもセッションの
                        # キャラクターへ揃える。ここを揃えないと、Bの人格で
                        # 生成した応答をAの声・設定で読み上げてしまう。
                        if self.character_name != session_character_name:
                            try:
                                self._on_tts_character_switch(
                                    session_character_name,
                                    session_character_name,
                                )
                            except Exception as exc:
                                if self.response_handler:
                                    self.response_handler.llm_client = (
                                        original_handler_client
                                    )
                                raise RuntimeError(
                                    "セッションの音声キャラクターを適用できないため、"
                                    f"処理を中断しました: {session_character_name}: {exc}"
                                )
                        if self.character_name != session_character_name:
                            if self.response_handler:
                                self.response_handler.llm_client = original_handler_client
                            raise RuntimeError(
                                "セッションのキャラクター設定が反映されませんでした: "
                                f"{session_character_name}"
                            )
                        if self.response_handler:
                            self.response_handler.character_name = session_character_name
                    chat_persistence.apply_prompt_history_to_client(
                        llm_client,
                        session_id=session_id,
                        prompt_history=prompt_history,
                    )

                # Set session ID and project ID in LLM client
                if llm_client:
                    turn_user_context_snapshot = apply_turn_user_context_to_client(
                        llm_client,
                        sender_user_id=sender_user_id,
                        sender_display_name=sender_display_name,
                    )
                    if session_id:
                        llm_client.current_session_id = session_id
                    if project_id:
                        llm_client.current_project_id = project_id
                        print(f"[VoiceChatMode] Set project_id: {project_id}")
                    llm_client.generation_policy = generation_policy_for_profile(
                        generation_profile
                    )
                    llm_client.current_include_project_context = bool(include_project_context)
                    llm_client.current_edit_message_id = edit_message_id
                    llm_client.current_response_model = response_model
                    llm_client.external_persistence_enabled = bool(
                        user_message or (skip_user_persistence and session_id)
                    )
                    llm_client._hold_cross_session_index = True

                    if agent_execution is not None:
                        from ...llm.harness_instructions import with_common_harness_instructions

                        prompt = agent_execution.system_prompt
                        if agent_execution.default_chat_agent:
                            getter = (getattr(llm_client, "_build_effective_system_prompt", None)
                                      or getattr(llm_client, "_build_effective_instructions", None))
                            base_prompt = str(getter() if callable(getter) else getattr(llm_client, "system_prompt", "") or "").strip()
                            prompt = "\n\n".join(part for part in (base_prompt, prompt) if part)
                        setter = (getattr(llm_client, "set_isolated_system_prompt", None)
                                  or getattr(llm_client, "set_system_prompt", None))
                        if callable(setter):
                            setter(with_common_harness_instructions(prompt))
                # ストリーミングコールバック: WebSocket経由でフロントエンドにイベントを配信
                stream_callback = None
                steering_callback = None
                used_streaming = False
                memory_character_context_token = None
                if session_id and llm_client:
                    session_character_for_memory = str(
                        session_character_name
                        or getattr(llm_client, "character_name", "")
                        or ""
                    ).strip()
                    if session_character_for_memory:
                        try:
                            from ...tools.memory.memory_tools import (
                                set_current_memory_character_name,
                            )

                            memory_character_context_token = (
                                set_current_memory_character_name(
                                    session_character_for_memory
                                )
                            )
                        except Exception:
                            memory_character_context_token = None
                supports_streaming = bool(
                    llm_client and hasattr(llm_client, '_run_streamed_with_callback')
                )
                if session_id and self.web_interface and hasattr(self.web_interface, 'consume_generation_steering'):
                    web_iface = self.web_interface
                    async def _steering_callback():
                        result = web_iface.consume_generation_steering(session_id)
                        if inspect.isawaitable(result):
                            result = await result
                        return result or []
                    steering_callback = _steering_callback

                if self.web_interface and hasattr(self.web_interface, 'broadcast_stream_event'):
                    web_iface = self.web_interface
                    content_stream_events = {
                        "stream_start",
                        "stream_token",
                        "stream_end",
                        "stream_cancelled",
                    }
                    async def _stream_callback(event_type: str, data: dict):
                        nonlocal used_streaming
                        if not supports_streaming:
                            if event_type in content_stream_events and not (
                                event_type == "stream_end" and data.get("status") == "failed"
                            ):
                                return
                        elif event_type in content_stream_events:
                            used_streaming = True
                        try:
                            event_data = dict(data)
                            if session_id:
                                event_data["session_id"] = session_id
                            if agent_run_id:
                                event_data["agent_run_id"] = agent_run_id
                            tool_result = event_data.get("tool_result")
                            if (
                                event_type == "tool_end"
                                and isinstance(tool_result, dict)
                            ):
                                search_tool_results.append(tool_result)
                            result = web_iface.broadcast_stream_event(event_type, event_data)
                            if inspect.isawaitable(result):
                                await result
                        except Exception as e:
                            print(f"[VoiceChatMode] ストリーミングイベント送信エラー: {e}")
                    stream_callback = _stream_callback

                # 通常のLLM処理
                task_id = self.response_handler._generate_task_id()
                try:
                    generation_kwargs = {
                        "image_data": image_data,
                        "stream_callback": stream_callback,
                    }
                    try:
                        generation_signature = inspect.signature(
                            self.response_handler._generate_response_only
                        )
                        parameters = generation_signature.parameters
                        accepts_kwargs = any(
                            parameter.kind == inspect.Parameter.VAR_KEYWORD
                            for parameter in parameters.values()
                        )
                        if accepts_kwargs or "evidence_user_input" in parameters:
                            generation_kwargs["evidence_user_input"] = persist_content
                        if "steering_callback" in generation_signature.parameters:
                            generation_kwargs["steering_callback"] = steering_callback
                    except (TypeError, ValueError):
                        pass
                    from ...services.character_engine.provider import speaker_response

                    with speaker_response(character_turn):
                        response = await self.response_handler._generate_response_only(
                            task_id,
                            llm_message,
                            "web",
                            **generation_kwargs,
                        )
                finally:
                    if memory_character_context_token is not None:
                        try:
                            from ...tools.memory.memory_tools import (
                                reset_current_memory_character_name,
                            )

                            reset_current_memory_character_name(
                                memory_character_context_token
                            )
                        except Exception:
                            pass
                    if self.response_handler:
                        self.response_handler.llm_client = original_handler_client
                    if llm_client:
                        llm_client.current_session_id = None
                        llm_client.current_project_id = None
                        llm_client.generation_policy = generation_policy_for_profile(None)
                        llm_client.current_include_project_context = None
                        llm_client.current_edit_message_id = None
                        llm_client.current_response_model = None
                        llm_client.external_persistence_enabled = False
                        restore_turn_user_context_on_client(
                            llm_client,
                            turn_user_context_snapshot,
                        )

                if response:
                    await persist_assistant_reply(response)
                    if character_turn is not None:
                        from ...services.character_engine.service import finish_turn

                        await finish_turn(character_turn, character_reply_id, getattr(self, "config", None))

                # ストリーミング未使用時のみnew_messageで応答を送信
                if response and self.web_interface and not used_streaming:
                    self.web_interface.add_assistant_message(response, session_id=session_id)
                elif not response:
                    # 失敗理由を分類し、ユーザーには原因と次の行動が分かる文言を返す。
                    failure = getattr(
                        self.response_handler, "last_generation_failure", None
                    ) or empty_response_failure()
                    print(
                        f"[VoiceChatMode] 応答生成失敗[{failure.kind}]: "
                        f"{failure.technical_detail}"
                    )
                    failure_reply = failure.user_message
                    await persist_assistant_reply(failure_reply)
                    if self.web_interface:
                        self.web_interface.add_assistant_message(
                            failure_reply, session_id=session_id
                        )
            
            # Handle TTS and playback in background with resource locks
            if response and self.response_handler.tts_manager and self.response_handler.player:
                asyncio.create_task(
                    self.response_handler._speak_response_background(task_id, response)
                )
            
        except Exception as e:
            import traceback
            error_details = traceback.format_exc()
            print(f"❌ メッセージ処理エラー: {e}")
            print(f"📝 詳細: {error_details}")
            error_reply = f"申し訳ありません。応答生成中にエラーが発生しました: {e}"
            if session_id:
                try:
                    async def _persist_error() -> None:
                        nonlocal index_memory_manager
                        llm_client = (
                            self.response_handler.llm_client
                            if hasattr(self.response_handler, "llm_client")
                            else None
                        )
                        chat_persistence = self._get_chat_turn_persistence(llm_client)
                        index_memory_manager = chat_persistence.memory_manager
                        fence_checker = getattr(
                            self.web_interface, "_is_fenced_generation_run", None
                        )
                        is_fenced = bool(
                            agent_run_id
                            and callable(fence_checker)
                            and fence_checker(session_id, agent_run_id)
                        )
                        if not is_fenced:
                            assistant_message = await chat_persistence.save_assistant_message(
                                session_id=session_id,
                                content=error_reply,
                                metadata={
                                    **self._get_chat_turn_metadata(llm_client),
                                    **(
                                        {"agent_run_id": agent_run_id}
                                        if agent_run_id
                                        else {}
                                    ),
                                },
                                message_id=getattr(
                                    llm_client, "current_assistant_message_id", None
                                ),
                            )
                            await self._broadcast_conversation_persisted(
                                session_id=session_id,
                                role="assistant",
                                message_id=(
                                    str(assistant_message.id)
                                    if assistant_message
                                    else None
                                ),
                                agent_run_id=agent_run_id,
                                created_at=getattr(assistant_message, "created_at", None),
                                client_message_id=client_message_id,
                            )
                        else:
                            print(
                                "[VoiceChatMode] fenced late error persistence skipped: "
                                f"{agent_run_id}"
                            )

                    lock_getter = getattr(
                        self.web_interface, "_generation_persistence_lock", None
                    )
                    lock = (
                        lock_getter(session_id, agent_run_id)
                        if callable(lock_getter) and agent_run_id
                        else None
                    )
                    if lock is None:
                        await _persist_error()
                    else:
                        async with lock:
                            await _persist_error()
                except Exception as persist_error:
                    print(
                        f"[VoiceChatMode] エラー応答の保存に失敗しました: {persist_error}"
                    )
            try:
                if self.web_interface:
                    self.web_interface.add_assistant_message(
                        error_reply,
                        session_id=session_id,
                    )
            except Exception as web_error:
                print(f"❌ Webインターフェースエラー送信失敗: {web_error}")
        finally:
            for title_work in pending_titles:
                schedule_after_visible_response(
                    title_work,
                    name="conversation-title",
                )
            end_response_model_use(self, response_model_cache_use)
            if agent_client_owned:
                if self.response_handler is not None and original_handler_client is not None:
                    self.response_handler.llm_client = original_handler_client
                cleanup = getattr(llm_client, "cleanup", None)
                if callable(cleanup):
                    try:
                        cleanup_result = cleanup()
                        if inspect.isawaitable(cleanup_result):
                            await cleanup_result
                    except Exception as exc:
                        print(f"[VoiceChatMode] Agent client cleanup failed: {exc}")
            schedule_deferred_session_index(index_memory_manager, session_id)
            schedule_deferred_session_index(
                getattr(llm_client, "memory_manager", None),
                session_id,
            )
            if llm_client is not None:
                llm_client._hold_cross_session_index = False
            if agent_execution_context is not None:
                await agent_execution_context.__aexit__(None, None, None)
            if agent_workspace_scope_token is not None:
                from ...llm.tool_policy import reset_current_agent_workspace_scope
                reset_current_agent_workspace_scope(agent_workspace_scope_token)
            if agent_run_scope_token is not None:
                from ...security.agent_run_scope import reset_run_scope
                reset_run_scope(agent_run_scope_token)
            if agent_tool_scope_token is not None:
                from ...llm.tool_policy import reset_current_agent_tool_scope
                reset_current_agent_tool_scope(agent_tool_scope_token)
            if agent_context_token is not None:
                reset_turn_context(agent_context_token)
            if persisted_message_context_token is not None:
                reset_turn_context(persisted_message_context_token)
            reset_turn_context(turn_context_token)
            if agent_run_context_token is not None:
                reset_current_agent_run_id(agent_run_context_token)
    
    async def _cleanup_mode_specific(self):
        """Cleanup voice chat mode specific resources"""
        # Stop voice handler
        self._running_flag[0] = False
        
        try:
            # Stop recording
            if self.voice_handler:
                try:
                    stop_result = self.voice_handler.stop_recording()
                    if inspect.isawaitable(stop_result):
                        await stop_result
                except Exception as e:
                    # Do not leave the runtime voice status stuck in recording
                    # when a device/worker teardown fails.  The outer
                    # ``finally`` still resets all status fields.
                    print(f"音声録音停止エラー: {e}")

            # Stop any ongoing playback
            if self.player:
                self.player.stop()

            # Cleanup TTS
            if self.tts_manager:
                if hasattr(self.tts_manager, 'cleanup'):
                    try:
                        if asyncio.iscoroutinefunction(self.tts_manager.cleanup):
                            await self.tts_manager.cleanup()
                        else:
                            self.tts_manager.cleanup()
                    except Exception as e:
                        print(f"TTSクリーンアップエラー: {e}")

            # Cleanup web interface
            if self.web_interface:
                try:
                    print("[Web] Webインターフェースを終了しました")
                except Exception as e:
                    print(f"[Web] Webインターフェース終了エラー: {e}")
        finally:
            # Reset after every other teardown step so late callbacks cannot
            # leave the final HTTP-polling snapshot stale.
            self._reset_voice_status()

    def _reset_voice_status(self) -> None:
        """Reset the WebUI runtime voice status after voice mode exits.

        ``RuntimeVoiceStatus`` is held by the WebChatServer instance rather
        than by the recording worker.  If teardown only stops the worker, a
        subsequent Context Rail poll can continue to see ``ready`` or stale
        RMS/recording values.  Each setter is best effort so one failed
        notification cannot prevent the remaining fields from being reset.
        """
        if not self.web_interface:
            return

        for method_name, value in (
            ("set_voice_recognition_ready", False),
            ("set_recording_state", False),
            ("update_rms", 0.0),
        ):
            setter = getattr(self.web_interface, method_name, None)
            if not callable(setter):
                continue
            try:
                setter(value)
            except Exception as e:
                print(f"[Web] 音声ステータスリセットエラー ({method_name}): {e}")
