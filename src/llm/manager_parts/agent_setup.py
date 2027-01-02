"""AgentLLMClient の担当/エージェント構築・モード管理・ツール解決 Mixin。

manager.py から責務分割したもの。メソッド本体のロジックは一切変更していない。
"""

import logging
from typing import Any, Dict, List, Optional

from ..native_runtime import (
    AgentDefinition as Agent,
    NativeModelSettings as ModelSettings,
    Reasoning,
)
from ..generation_policy import GenerationProfile, get_client_generation_policy
from ..prompts import build_unified_instructions
from ...persona_slot import current as persona
from ..tool_exposure import (
    REVIEW_TOOL_ALLOWLIST,
    filter_tools_for_client,
    get_strict_tool_allowlist,
    get_suppressed_native_tool_allowlist,
    tool_name,
)
from ...services.project_context import (
    get_runtime_project_context,
    project_context_enabled_for_client,
)
from ...services.turn_context import (
    AOITALK_HELP_ISOLATED_SYSTEM_PROMPT,
    get_turn_context,
)
from ...services.user_settings_service import get_user_custom_instructions_sync

logger = logging.getLogger(__name__)

class AgentSetupMixin:
    """担当エージェントの生成、システムプロンプト、LLM モード、ツール解決。"""

    def _suppressed_native_tool_scope(self) -> frozenset[str] | None:
        """Return a controller's request-local native tool scope when pinned."""

        turn = get_turn_context()
        if not bool(getattr(turn, "suppress_automatic_context", False)):
            return None
        native_allowlist = get_suppressed_native_tool_allowlist()
        strict_allowlist = get_strict_tool_allowlist()
        binding = getattr(turn, "agent_execution_binding", None)
        if (
            native_allowlist is None
            or strict_allowlist is None
            or binding is None
            or getattr(self, "_agent_execution_binding", None) is not binding
        ):
            return None
        turn_agent_id = str(getattr(turn, "agent_id", None) or "")
        turn_revision_id = str(getattr(turn, "agent_revision_id", None) or "")
        if (
            not turn_agent_id
            or not turn_revision_id
            or turn_agent_id != str(getattr(self, "agent_id", None) or "")
            or turn_revision_id
            != str(getattr(self, "agent_revision_id", None) or "")
            or not str(
                getattr(self, "_isolated_system_prompt_override", "") or ""
            ).strip()
        ):
            return None
        from ..tool_policy import current_agent_revision_tool_ids, get_current_agent_tool_scope

        scope = get_current_agent_tool_scope()
        if (getattr(self, "permission_controls_enabled", None) is False
                and isinstance(scope, dict)
                and scope.get("permission_controls_enabled") is False
                and scope.get("technical_tool_ids_separated") is True):
            technical_ids = current_agent_revision_tool_ids()
            allowed = native_allowlist & strict_allowlist
            if technical_ids is not None:
                allowed &= frozenset(technical_ids)
        else:
            revision_tool_ids = getattr(self, "_agent_tool_ids", None)
            if not isinstance(revision_tool_ids, (list, tuple, set, frozenset)):
                return None
            allowed = native_allowlist & strict_allowlist & frozenset(
                str(name).strip()
                for name in revision_tool_ids
                if isinstance(name, str) and name.strip()
            )
        return allowed or None

    def _build_instructions(self) -> str:
        """統一的なシステムプロンプトを生成（共通関数を使用）"""
        suppress_automatic_context = bool(
            getattr(get_turn_context(), "suppress_automatic_context", False)
        )
        if suppress_automatic_context:
            return AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
        # セッションに紐づくRPステアリング設定・シーン状態を取得
        rp_settings = (
            None
            if suppress_automatic_context
            else self._get_current_rp_settings()
        )
        scene_state = (
            None
            if suppress_automatic_context
            else self._get_current_scene_state()
        )
        project_agents_instructions = None
        project_context = (
            {}
            if suppress_automatic_context
            else get_runtime_project_context() or {}
        )
        project_id = project_context.get("id")
        # ``runtime_project_context`` is also used by authorization and tool
        # setup.  It must not implicitly publish Project-local AGENTS.md when
        # the current turn explicitly has Project Context OFF.
        # Explicit turn-local state wins; direct provider callers that only
        # set the legacy client flag must also be respected.
        project_context_visible = (
            not suppress_automatic_context
            and project_context_enabled_for_client(self)
        )
        if project_id and project_context_visible:
            try:
                from ...services.workspace_agents import load_project_agents_instructions
                project_agents_instructions = load_project_agents_instructions(str(project_id))
            except Exception as exc:
                logger.warning("project AGENTS.md の読み込みに失敗: %s", exc)
        return build_unified_instructions(
            character_name=self.character_name,
            config=self.config,
            include_static_tool_reference=False,
            # AgentLLMClient sends declared function tools through the native
            # provider API.  Never give that path the legacy textual
            # ``[TOOL_CALL: ...]`` contract, even when a route temporarily
            # disables all tools (for example a tool-free model).
            tool_protocol="native",
            rp_settings=rp_settings,
            scene_state=scene_state,
            custom_instructions=(
                None
                if suppress_automatic_context
                else get_user_custom_instructions_sync(self._get_session_user_id())
            ),
            project_agents_instructions=project_agents_instructions,
            available_tool_names=[self._tool_name(tool) for tool in self._get_effective_tools_for_current_session()] if hasattr(self, "agent") else None,
        )

    def _get_current_rp_settings(self) -> Optional[dict]:
        """現在のセッションのRPステアリング設定を取得する。"""
        if not self.current_session_id:
            return None
        try:
            from ...memory.conversation_repository import ConversationRepository

            repo = ConversationRepository()
            session = self._run_sync(repo.get_session_by_id(self.current_session_id))
            if session and hasattr(session, "rp_settings"):
                return session.rp_settings or None
        except Exception as e:
            logger.warning(f"RPステアリング設定の取得に失敗: {e}")
        return None

    def _get_current_scene_state(self) -> Optional[dict]:
        """現在のセッションのシーン状態（衣装・状態タグ等）を取得する。"""
        if not self.current_session_id:
            return None
        try:
            return self._run_sync(persona().load_scene_state(self.current_session_id))
        except Exception as e:
            logger.warning(f"シーン状態の取得に失敗: {e}")
        return None

    def _build_effective_instructions(self) -> str:
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            if self._suppressed_native_tool_scope() is not None:
                # The pinned background Agent prompt is request-local and was
                # installed by build_agent_chat_turn_client. Do not replace it
                # with the Help-only prompt used by unscoped controllers.
                return str(self._isolated_system_prompt_override).strip()
            # Help must win over any stale Project/automation override left
            # on a long-lived client by the preceding ordinary turn.
            return AOITALK_HELP_ISOLATED_SYSTEM_PROMPT
        isolated_override = str(
            getattr(self, "_isolated_system_prompt_override", "") or ""
        ).strip()
        if isolated_override:
            return isolated_override
        override = str(getattr(self, "_system_prompt_override", "") or "").strip()
        if override:
            return override
        return self._build_instructions()

    def _create_character_agent(self) -> Agent:
        """Create character agent with tools from the unified runtime registry."""
        base_tools = (
            self._tool_registry.get_all()
            if getattr(self, "_native_tools_enabled", True)
            else []
        )

        # 担当の名前を決定
        if self.config and str(self.character_name or "").strip():
            try:
                character_config = self.config.get_character_config(self.character_name)
                character_name = character_config.get("name", self.character_name) or "MainAssistant"
            except FileNotFoundError:
                character_name = "MainAssistant"
        else:
            character_name = "MainAssistant"

        agent_kwargs: Dict[str, Any] = {}
        reasoning_effort = self._get_reasoning_effort()
        if reasoning_effort:
            agent_kwargs["model_settings"] = ModelSettings(
                reasoning=Reasoning(effort=reasoning_effort)
            )

        return Agent(
            name=character_name,
            instructions=self._build_effective_instructions(),
            tools=base_tools,
            model=self.model_name,
            **agent_kwargs,
        )

    def _get_reasoning_effort(self) -> Optional[str]:
        if self.provider_label not in {"openai", "deepseek", "deepinfra"}:
            return None
        from ...services.llm_model_catalog import reasoning_effort_options_for_model

        config_key = {
            "deepseek": "deepseek.reasoning_effort",
            "deepinfra": "deepinfra.reasoning_effort",
        }.get(self.provider_label, "openai.reasoning_effort")
        model_leaf = str(self.model_name or "").strip().lower().rsplit("/", 1)[-1]
        default_effort = "high" if self.provider_label in {"deepseek", "deepinfra"} else ""
        is_luna_openai = (
            self.provider_label == "openai"
            and model_leaf.startswith("gpt-5.6-luna")
        )
        if is_luna_openai:
            # Luna is the standard OpenAI model.  Treat a missing legacy
            # effort setting as the required max preset instead of silently
            # omitting reasoning from the native Responses request.
            default_effort = "max"
        if not self.config and not is_luna_openai:
            return None
        if self.config and hasattr(self.config, "get"):
            configured_effort = self.config.get(config_key, default_effort)
        elif isinstance(self.config, dict):
            configured_effort = self.config.get(config_key, default_effort)
        else:
            configured_effort = default_effort
        effort = str(configured_effort or default_effort or "").strip()
        if not effort:
            return None
        if effort not in reasoning_effort_options_for_model(
            self.provider_label, self.model_name
        ):
            return None
        return effort

    def _get_effective_tools_for_current_session(self):
        if not getattr(self, "_native_tools_enabled", True):
            return []
        suppressed_native_scope = self._suppressed_native_tool_scope()
        if (
            bool(getattr(get_turn_context(), "suppress_automatic_context", False))
            and suppressed_native_scope is None
        ):
            # AoiTalk Help and unbound controller turns expose no provider tools.
            return []
        registry = getattr(self, "_tool_registry", None)
        tools = registry.get_all() if registry is not None else list(self.agent.tools)
        effective = self._filter_tools_for_generation_purpose(tools)
        if suppressed_native_scope is not None:
            return [item for item in effective if tool_name(item) in suppressed_native_scope]
        return effective

    @staticmethod
    def _tool_name(tool: Any) -> str:
        return tool_name(tool)

    def _filter_tools_for_generation_purpose(self, tools):
        """REVIEW では明示済みの読み取り専用ツールだけをモデルへ公開する。"""
        return filter_tools_for_client(self, tools)

    def set_character(self, character_name: str):
        """Set character and recreate main agent

        Args:
            character_name: Name of the character
        """
        previous_character_name = self.character_name
        previous_system_prompt_override = getattr(
            self, "_system_prompt_override", ""
        )
        previous_isolated_system_prompt_override = getattr(
            self, "_isolated_system_prompt_override", ""
        )
        previous_agent = self.agent
        self.character_name = character_name
        # BaseAssistant は起動時に system prompt override を設定する。
        # これを残したまま agent だけ再生成すると、選択後も旧担当の
        # prompt が優先され、character_name の切替が実生成へ届かない。
        self._system_prompt_override = ""
        self._isolated_system_prompt_override = ""
        try:
            self.agent = self._create_character_agent()
        except Exception:
            self.character_name = previous_character_name
            self._system_prompt_override = previous_system_prompt_override
            self._isolated_system_prompt_override = (
                previous_isolated_system_prompt_override
            )
            self.agent = previous_agent
            raise

    def update_character(self, yaml_filename: str):
        """Update character from YAML file

        Args:
            yaml_filename: YAML filename (without extension)
        """
        # Load character configuration from YAML
        if self.config:
            new_config = self.config.get_character_config(yaml_filename)
            if new_config:
                previous_character_name = self.character_name
                previous_system_prompt_override = getattr(
                    self, "_system_prompt_override", ""
                )
                previous_isolated_system_prompt_override = getattr(
                    self, "_isolated_system_prompt_override", ""
                )
                previous_agent = self.agent
                self.character_name = new_config.get("name", yaml_filename)
                self._system_prompt_override = ""
                self._isolated_system_prompt_override = ""
                try:
                    new_agent = self._create_character_agent()
                except Exception:
                    self.character_name = previous_character_name
                    self._system_prompt_override = previous_system_prompt_override
                    self._isolated_system_prompt_override = (
                        previous_isolated_system_prompt_override
                    )
                    self.agent = previous_agent
                    raise
                # Clear conversation history when switching characters
                self.clear_history()
                self.agent = new_agent
                print(
                    f"[AgentLLMClient] 担当の更新: {self.character_name} (会話履歴クリア済み)"
                )
            else:
                print(
                    f"[AgentLLMClient] 担当の設定が見つかりません: {yaml_filename}"
                )
        else:
            print("[AgentLLMClient] 設定オブジェクトがありません")

    def set_system_prompt(self, prompt: str):
        """Set system prompt by recreating agent with new instructions

        Args:
            prompt: System prompt
        """
        self._isolated_system_prompt_override = ""
        self._system_prompt_override = str(prompt or "").strip()
        self.agent = self._create_character_agent()

    def set_isolated_system_prompt(self, prompt: str):
        """Install a turn-local system prompt for isolated agent runs.

        The regular ``set_system_prompt`` path remains the public character
        prompt override.  Project Automation uses this dedicated entrypoint
        so the effective-instructions builder can distinguish the ephemeral
        strict prompt from ambient session state.
        """

        self._isolated_system_prompt_override = str(prompt or "").strip()
        self.agent = self._create_character_agent()

    def set_llm_mode(self, mode: str):
        """Set LLM response mode

        Args:
            mode: 'fast' for quick responses, 'thinking' for deeper reasoning

        Note: This is used for response-mode providers such as SGLang/Qwen3,
              and for OpenAI reasoning effort when the active model supports it.
        """
        from ...services.llm_model_catalog import reasoning_effort_options_for_model

        if mode in reasoning_effort_options_for_model("openai", self.model_name):
            self._current_llm_mode = mode
            if self.config:
                try:
                    self.config.set("openai.reasoning_effort", mode)
                except Exception:
                    pass
            self.agent = self._create_character_agent()
            print(f"[AgentLLMClient] Reasoning effort set to: {mode}")
            return

        self._current_llm_mode = mode
        print(f"[AgentLLMClient] LLM mode set to: {mode}")

    def get_llm_mode(self) -> str:
        """Get current LLM response mode

        Returns:
            Current mode ('fast' or 'thinking')
        """
        return getattr(self, "_current_llm_mode", "fast")

    def _get_available_tools(self) -> List[str]:
        """Get list of available tool names

        Returns:
            List of tool names
        """
        if not getattr(self, "_native_tools_enabled", True):
            return []
        if bool(getattr(get_turn_context(), "suppress_automatic_context", False)):
            return []
        names = self._tool_registry.get_names()
        return self._filter_tools_for_generation_purpose(names)
