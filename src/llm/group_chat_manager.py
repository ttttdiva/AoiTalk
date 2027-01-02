"""グループチャット応答管理"""

import asyncio
import logging
import re
import time
from typing import List, Dict, Any, Optional

from ..config import Config
from .prompts import build_unified_instructions
from ..services.character_service import get_character_for_prompt, _run_sync
from ..services.turn_context import get_turn_context
from .conversation_context import normalize_usage, persist_usage_sync
from .deployment_resolver import canonical_model_for_provider, is_retired_model
from .native_transport import (
    _NATIVE_GROUP_PROVIDERS,
    _config_get,
    _first_config_value,
    _normalized_model,
    _resolve_native_transport,
)
from .generation_error import GenerationErrorKind, classify_generation_error

logger = logging.getLogger(__name__)


class _GroupSpeaker:
    """Expose the live manager identity and one immutable speaker choice."""

    def __init__(self, manager: "GroupChatManager", slug: str) -> None:
        self.manager = manager
        self.character_name = slug

    @property
    def current_session_id(self):
        return self.manager.current_session_id

    @property
    def session_user_id(self):
        return self.manager.session_user_id


class _GroupUsageClient:
    """Identity adapter for the shared synchronous usage persistence helper."""

    def __init__(
        self,
        *,
        user_id: str | None,
        session_id: str | None,
        project_id: str | None,
        agent_name: str | None,
    ) -> None:
        self._user_id = user_id
        self.current_session_id = session_id
        self.current_project_id = project_id
        self.character_name = agent_name

    def _get_session_user_id(self) -> str:
        return self._user_id or "default_user"


def _provider_model(config: Any, provider: str, fallback: str = "") -> str:
    value = _first_config_value(
        config,
        (f"{provider}.model", f"{provider}_model"),
        default=fallback,
    )
    resolved = str(value or fallback).strip()
    if is_retired_model(resolved):
        return canonical_model_for_provider(config, provider)
    return resolved or canonical_model_for_provider(config, provider)


# Where the chat-selected route of a group turn came from.  Both rank below an
# explicit Character route and above the runtime Main / provider default.
GROUP_ROUTE_SOURCE_RESPONSE_MODEL = "response_model"
GROUP_ROUTE_SOURCE_SESSION_MAIN = "session_main_route"


def resolve_group_chat_route(
    session_context: Any = None,
    response_model: Any = None,
) -> tuple[dict[str, str] | None, str | None]:
    """Return the route the user selected for this group chat, if any.

    The route chosen in the composer for the turn (``response_model``) wins,
    then the route persisted on the conversation (``Session effective`` in the
    chat settings).  ``None`` means the chat has no explicit selection and the
    runtime Main route applies.  A routing profile names no single model and
    is ignored here, so the turn keeps using the Main route.
    """
    from .manager import TARGET_CLIENT_PROVIDERS

    def _usable(raw: Any) -> dict[str, str] | None:
        if not isinstance(raw, dict):
            return None
        provider = str(raw.get("provider") or "").strip().lower()
        model = _normalized_model(raw.get("model"))
        if (
            not provider
            or not model
            or provider not in TARGET_CLIENT_PROVIDERS
            or provider == "routing-profile"
            or is_retired_model(model)
        ):
            return None
        effort = str(
            raw.get("reasoning_effort") or raw.get("effort") or ""
        ).strip().lower()
        route = {"provider": provider, "model": model}
        if effort:
            route["reasoning_effort"] = effort
        return route

    route = _usable(response_model)
    if route is not None:
        return route, GROUP_ROUTE_SOURCE_RESPONSE_MODEL
    try:
        from ..services.conversation_session_selection import (
            read_session_llm_settings,
            session_main_route_override_for_binding,
        )

        session_route = session_main_route_override_for_binding(
            read_session_llm_settings(session_context)
        )
    except Exception:
        logger.debug("Group chat session route could not be read", exc_info=True)
        session_route = None
    route = _usable(session_route)
    if route is not None:
        return route, GROUP_ROUTE_SOURCE_SESSION_MAIN
    return None, None


def without_speaker(text: Any, *names: Any) -> str:
    """The line alone: some models start it with the speaker's name, as the history shows it."""
    known = "|".join(re.escape(str(name)) for name in names if name)
    return re.sub(rf"^\s*(?:\[(?:{known})\]|(?:{known}))\s*[:：]\s*", "", str(text or ""), count=1) if known else str(text or "")


def group_response_failure_text(
    character_name: Any, error: BaseException, *, provider: Any = None
) -> str:
    """Build the in-chat text shown when a character's reply could not be made.

    The reason (balance, rate limit, authentication, ...) is taken from the same
    classification as the regular chat, so the provider name matches the one
    that actually failed.  Unclassified errors keep the bare notice: their raw
    detail is not shown to the other participants of the group.
    """

    notice = f"{character_name or '???'}の応答生成に失敗しました"
    try:
        failure = classify_generation_error(error, provider=provider)
    except Exception:
        failure = None
    if (
        failure is None
        or failure.kind == GenerationErrorKind.UNKNOWN
        or not failure.user_message
    ):
        return f"[{notice}]"
    return f"[{notice}: {failure.user_message}]"


class GroupChatManager:
    """複数キャラクターの同時会話を管理する"""

    def __init__(
        self,
        config: Config,
        character_slugs: List[str],
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        chat_route: dict[str, str] | None = None,
        chat_route_source: str | None = None,
    ):
        self.config = config
        self.character_slugs = character_slugs
        # The model the user selected for this chat (see
        # ``resolve_group_chat_route``).  Characters without a provider/model
        # of their own answer with it.
        self.chat_route = dict(chat_route) if chat_route else None
        self.chat_route_source = (
            (chat_route_source or GROUP_ROUTE_SOURCE_SESSION_MAIN)
            if self.chat_route
            else None
        )
        self._character_cache = {}
        self.failed_speakers: set[str] = set()
        # API callers predating explicit identity arguments continue to work;
        # request-scoped turn context is used as the fallback below.
        self.user_id = user_id
        self.session_user_id = user_id
        self.session_id = session_id
        self.project_id = project_id
        self.current_session_id = session_id
        self.current_project_id = project_id
        # Additive per-character route evidence for diagnostics.  Group chat
        # keeps its existing TokenUsage rows; this compact projection is also
        # useful to callers that already collect runtime metadata.
        self.route_metadata: dict[str, Any] = {}

    def _usage_client(self, char_data: dict[str, Any]) -> _GroupUsageClient:
        turn_context = get_turn_context()
        user_id = (
            self.user_id
            or getattr(self, "session_user_id", None)
            or turn_context.user_id
            or _config_get(self.config, "user_id")
            or "default_user"
        )
        session_id = (
            self.current_session_id
            or getattr(self, "session_id", None)
            or turn_context.session_id
            or _config_get(self.config, "session_id")
        )
        project_id = (
            self.current_project_id
            or getattr(self, "project_id", None)
            or turn_context.project_id
            or _config_get(self.config, "project_id")
        )
        return _GroupUsageClient(
            user_id=str(user_id).strip() if user_id else None,
            session_id=str(session_id).strip() if session_id else None,
            project_id=str(project_id).strip() if project_id else None,
            agent_name=str(char_data.get("name") or char_data.get("slug") or "Character"),
        )

    def _persist_usage_records(
        self,
        char_data: dict[str, Any],
        usage_records: Any,
        *,
        provider: str,
        model: str,
        started_at: float,
    ) -> None:
        """Persist native runtime records one-for-one, without inventing usage."""

        for usage in usage_records or []:
            try:
                normalized = normalize_usage(
                    usage,
                    provider=provider,
                    resolved_model=(
                        usage.get("resolved_model")
                        if isinstance(usage, dict)
                        else getattr(usage, "resolved_model", None)
                    ),
                )
                if not normalized:
                    continue
                if (
                    normalized.get("input_tokens") is None
                    and normalized.get("output_tokens") is None
                ):
                    continue
                persist_usage_sync(
                    self._usage_client(char_data),
                    provider=provider,
                    model=model,
                    usage=normalized,
                    request_type="chat",
                    # NativeRunResult does not expose per-request timing; do
                    # not charge the whole multi-round elapsed time to every
                    # row.
                    latency_ms=0,
                    is_streaming=False,
                )
            except Exception:
                logger.debug("グループチャットusageの保存に失敗しました", exc_info=True)

    async def generate_responses(
        self,
        user_message: str,
        history: List[Dict[str, Any]],
        strategy: str = "round_robin",
        source_message_id: str | None = None,
    ) -> List[Dict[str, Any]]:
        """各キャラクターの応答を順番に生成する

        strategy: "round_robin" / "random"
        戻り値: [{"character_slug": "xxx", "character_name": "XXX", "content": "応答"}]
        """
        turn_order = self._get_turn_order(strategy)
        responses = []
        from ..services.character_engine.service import prepare_turn, shared_group_history
        from ..services.character_engine.store import encoded

        self.character_turns = {}
        self.failed_speakers.clear()

        for slug in turn_order:
            turn = await prepare_turn(self.session_id, self.user_id, slug, source_message_id)
            if turn is not None and not turn.present:
                continue
            vellium = turn is not None and turn.engine == "vellium"
            if not vellium:
                char_data = await self._get_character(slug)
                if not char_data:
                    continue
                prompt = self._build_character_prompt(char_data, [], "", [])
            # Never put generated dialogue in system instructions. The group
            # transcript may include turns missed by this speaker.
            observed = [
                {"speaker": r["character_name"], "content": r["content"]}
                for r in responses if r["character_slug"] not in self.failed_speakers
            ]
            if turn is not None:
                visible = turn.history[-50:]
            elif self.session_id:
                visible = await shared_group_history(self.session_id, self.user_id, source_message_id, slug)
            else:
                visible = history[-50:]
            current = encoded({
                "current_message": user_message, "previous_replies": observed,
                "witnessed_history": visible,
            })

            # LLM呼び出し（native runtimeで直接API呼び出し）
            if vellium:
                from ..services import character_service
                from ..services.character_engine import provider
                from ..services.character_engine.store import conflict

                with provider.speaker_response(turn):
                    window = provider.current_window()
                    if window is None:
                        raise conflict()
                    client = _GroupSpeaker(self, slug)
                    window.verify(client)
                    # Only a present speaker keeps this message's attachment text.
                    provider.remember_attachments(window, user_message)
                    # A long-lived manager can retain a different card or model
                    # for this slug. Read the current route for this speaker only.
                    char_data = await character_service.get_character_for_prompt(slug)
                    if not char_data:
                        raise conflict()
                    # LoreBook keys: the witnessed history sent below, this message and
                    # the replies this speaker heard in this round, never another's view.
                    prompt = await window.instructions(
                        client, card=char_data, lore_start=max(0, len(window.history) - 50),
                        lore_extra=tuple(str(item["content"]) for item in observed),
                    )
                    from ..services.character_engine.tools import render, respond

                    if window.tools is not None and window.tools.results:
                        from ..services.character_engine.tools import RESULT_LABEL, result_block

                        # Only this speaker's own finished requests, as data.
                        current = f"{current}\n\n[{RESULT_LABEL}]\n{result_block(window.tools.results)}"

                    async def speak(system, extra, window=window, client=client,
                                    char_data=char_data, current=current):
                        await window.check_before_send(client)
                        # The Vellium instructions already include private state.
                        return await self._call_llm(
                            char_data, system, current + "\n\n" + render(extra) if extra else current,
                        )

                    content = await respond(window.tools, self.config, prompt, speak)
            else:
                content = await self._call_llm(char_data, prompt, turn.prompt(current) if turn else current)
            content = without_speaker(content, char_data.get("name"), slug)
            if not content:
                self.failed_speakers.add(slug)
            if turn is not None and slug not in self.failed_speakers:
                self.character_turns[slug] = turn

            response = {
                "character_slug": slug,
                "character_name": char_data.get("name", slug),
                "content": content,
            }
            responses.append(response)

        return responses

    def _get_turn_order(self, strategy: str) -> List[str]:
        if strategy == "random":
            import random

            order = list(self.character_slugs)
            random.shuffle(order)
            return order
        return list(self.character_slugs)  # round_robin

    async def _get_character(self, slug: str) -> Optional[Dict]:
        if slug not in self._character_cache:
            self._character_cache[slug] = await get_character_for_prompt(slug)
        return self._character_cache[slug]

    def _build_character_prompt(self, char_data, history, user_message, prev_responses):
        """グループチャット用のプロンプトを構築"""
        name = char_data.get("name", "")
        description = char_data.get("description", "")
        personality = char_data.get("personality_summary", "")
        tone = char_data.get("tone", "")
        scenario = char_data.get("scenario", "")
        example_messages = char_data.get("example_messages", "")
        system_prompt = char_data.get("system_prompt", "")

        sections = []
        sections.append(f"あなたは「{name}」として、グループチャットに参加しています。")
        sections.append(
            "他のキャラクターの発言も踏まえて、自分のキャラクターらしく応答してください。"
        )
        sections.append(
            "行動やナレーションは *アスタリスク* で囲み、台詞はそのまま記述してください。"
        )

        if description:
            sections.append(f"\n## キャラクター設定\n{description}")
        if personality:
            sections.append(f"\n## 性格\n{personality}")
        if tone:
            sections.append(f"\n## 口調\n{tone}")
        if scenario:
            sections.append(f"\n## シナリオ\n{scenario}")
        if example_messages:
            sections.append(f"\n## 会話例\n{example_messages}")
        if system_prompt:
            sections.append(f"\n## 追加指示\n{system_prompt}")

        # 他のキャラの直前の応答を含める
        if prev_responses:
            others = "\n".join(
                f"[{r['character_name']}]: {r['content']}" for r in prev_responses
            )
            sections.append(f"\n## 他のキャラクターの発言\n{others}")

        return "\n".join(sections)

    async def _call_client(self, config, provider, model, effort, prompt, user_input) -> str:
        """A model without the native transport answers through its own chat client."""
        from ..services.ephemeral_llm import generate_ephemeral_text_with_llm_client
        from ..services.session_llm_generation import cleanup_ephemeral_llm_client
        from .manager import create_llm_client_for_target
        from .route_billing import apply_main_route_billing

        client = await asyncio.to_thread(
            create_llm_client_for_target,
            apply_main_route_billing(config, {"provider": provider, "model": model}),
            provider=provider, model=model, effort=effort or "",
            provider_options={"enable_tools": False, "lightweight_client": True, "ephemeral_session_client": True},
        )
        try:
            client.current_session_id, client.session_user_id = self.session_id, self.user_id
            return await generate_ephemeral_text_with_llm_client(
                client, user_input, system_prompt=prompt, timeout_seconds=180, max_requests=1, raise_on_error=True,
            )
        finally:
            await cleanup_ephemeral_llm_client(client)

    async def _call_llm(self, char_data, prompt, user_input=""):
        """LLM APIを直接呼び出して応答を生成"""
        provider_hint: str | None = None
        try:
            from .native_runtime import (
                AgentDefinition,
                NativeModelSettings,
                Reasoning,
                run_native_agent_once,
            )
            from .deployment_resolver import (
                effective_config_overrides,
                preflight_deployment,
                resolve_llm_deployment,
            )

            persisted_provider = str(
                char_data.get("provider")
                or _config_get(self.config, "llm_provider", "openai")
                or "openai"
            ).strip().lower()
            raw_character_model = _normalized_model(char_data.get("model"))
            # A retired model may remain in a character row from an older
            # seed.  Treat it as unset and resolve the provider's canonical
            # model instead of forwarding it to any transport.
            character_model = (
                "" if is_retired_model(raw_character_model) else raw_character_model
            )
            raw_main_model = _normalized_model(_config_get(self.config, "llm_model"))
            persisted_config_provider = str(
                _config_get(self.config, "llm_provider", "openai") or "openai"
            ).strip().lower() or "openai"
            main_model = (
                ""
                if persisted_config_provider != persisted_provider
                or is_retired_model(raw_main_model)
                else raw_main_model
            )
            # Precedence: the Character's own provider/model, then the model
            # the user selected for this chat (turn selection, then the
            # conversation's persisted route), then the runtime Main route and
            # finally the provider default.
            chat_route = (
                self.chat_route
                if self.chat_route
                and not character_model
                and not str(char_data.get("provider") or "").strip()
                else None
            )
            if chat_route is not None:
                persisted_provider = chat_route["provider"]
                persisted_model = chat_route["model"]
            else:
                provider_model = _provider_model(self.config, persisted_provider)
                persisted_model = (
                    character_model
                    or main_model
                    or provider_model
                    or canonical_model_for_provider(self.config, persisted_provider)
                )
            provider_hint = persisted_provider
            if not persisted_model or is_retired_model(persisted_model):
                raise RuntimeError(
                    f"No safe model is configured for provider '{persisted_provider}'"
                )
            provider = persisted_provider
            model = _normalized_model(persisted_model)
            route_source = (
                self.chat_route_source or GROUP_ROUTE_SOURCE_SESSION_MAIN
                if chat_route is not None
                else "explicit_character_model"
                if character_model
                else "main_inherit"
                if main_model
                else "provider_default"
            )
            runtime_config = self.config
            transport_char_data = dict(char_data or {})
            if chat_route is not None:
                # A chat-selected route is served by its own provider; stale
                # per-character endpoint/credential fields never apply to it.
                transport_char_data.pop("base_url", None)
                transport_char_data.pop("api_key", None)

            # Group chat historically called ``run_native_agent_once`` directly
            # and therefore bypassed the deployment resolver used by the normal
            # LLM factory.  A stale persisted SGLang selection could consequently
            # open an SGLang endpoint even when Enterprise was fixed to Gemma/vLLM
            # (or another local backend).  Resolve the deployment before any
            # transport is built; fixed deployments always use their effective
            # provider/model/endpoint and never trust character-level endpoint
            # data.  In a non-fixed external deployment an unavailable persisted
            # provider is treated the same way.  Explicit per-request target
            # markers are preflighted and fail closed.
            deployment = resolve_llm_deployment(self.config)
            if deployment is not None:
                char_provider = str(char_data.get("provider") or "").strip().lower()
                char_model = str(char_data.get("model") or "").strip()
                char_base_url = str(char_data.get("base_url") or "").strip()

                # Character rows are persisted state, not request-scoped
                # engine switches.  They may contain provider/model/base_url
                # fields from an older deployment and therefore must not be
                # preflighted as if they were explicit overrides: doing so
                # would reject a stale SGLang endpoint before the fixed Gemma
                # overlay has a chance to replace it.  A caller that really
                # supplies a per-request target can opt in with the private
                # marker below (the public group-chat API currently has no
                # engine override field); only that marker is preflighted.
                explicit_target = bool(
                    char_data.get("_deployment_target_explicit")
                    or char_data.get("deployment_target_explicit")
                )
                target_data = char_data.get("_deployment_target")
                if not isinstance(target_data, dict):
                    target_data = char_data
                if explicit_target:
                    preflight_deployment(
                        self.config,
                        provider=(
                            str(
                                target_data.get("provider")
                                or char_provider
                                or persisted_provider
                            )
                            .strip()
                            .lower()
                        ),
                        model=str(target_data.get("model") or char_model or model),
                        base_url=(
                            str(target_data.get("base_url") or char_base_url).strip()
                            or None
                        ),
                    )

                available, _ = deployment.provider_available(persisted_provider)
                if deployment.fixed or not available:
                    provider = deployment.effective_provider
                    model = deployment.effective_model
                    # Do not carry stale per-character credentials/endpoints into
                    # a fixed deployment.  ``runtime.target_*`` in the overlay
                    # supplies the effective endpoint and key instead.
                    transport_char_data.pop("provider", None)
                    transport_char_data.pop("model", None)
                    transport_char_data.pop("base_url", None)
                    transport_char_data.pop("api_key", None)
                    transport_char_data["base_url"] = deployment.effective_base_url

                overrides = effective_config_overrides(self.config)
                if overrides:
                    # TargetConfig is imported lazily to avoid making the group
                    # manager depend on the main factory during module import.
                    from .manager import TargetConfig

                    runtime_config = TargetConfig(self.config, overrides)

            if provider not in _NATIVE_GROUP_PROVIDERS:
                self.route_metadata = {"provider": provider, "model": str(model), "route_source": route_source}
                return await self._call_client(
                    runtime_config, provider, str(model),
                    (chat_route or {}).get("reasoning_effort"), prompt, user_input,
                )
            effective_provider, transport = _resolve_native_transport(
                runtime_config,
                provider,
                model=str(model),
                char_data=transport_char_data,
            )
            self.route_metadata = {
                "provider": effective_provider,
                "model": str(model).strip() or None,
                "route_source": route_source,
            }
            logger.info(
                "[GroupChat] Character route: provider=%s model=%s source=%s",
                effective_provider,
                str(model).strip() or "(unset)",
                route_source,
            )
            model_settings = None
            if effective_provider == "openai":
                effort = str(
                    _config_get(runtime_config, "openai.reasoning_effort", "") or ""
                ).strip().lower()
                if (
                    chat_route is not None
                    and chat_route.get("reasoning_effort")
                    and chat_route["provider"] == effective_provider
                    and chat_route["model"] == str(model).strip()
                ):
                    # The effort the user picked next to the chat's model.
                    effort = chat_route["reasoning_effort"]
                model_leaf = str(model).strip().lower().rsplit("/", 1)[-1]
                if not effort and model_leaf.startswith("gpt-5.6-luna"):
                    effort = "max"
                try:
                    from ..services.llm_model_catalog import (
                        reasoning_effort_options_for_model,
                    )

                    supported_efforts = reasoning_effort_options_for_model(
                        "openai", str(model)
                    )
                except Exception:
                    supported_efforts = []
                if effort and effort in supported_efforts:
                    model_settings = NativeModelSettings(
                        reasoning=Reasoning(effort=effort)
                    )
            agent = AgentDefinition(
                name=char_data.get("name", "Character"),
                instructions=prompt,
                model=str(model),
                **(
                    {"model_settings": model_settings}
                    if model_settings is not None
                    else {}
                ),
            )
            started_at = time.perf_counter()
            consumer_lease = None
            if effective_provider == "openai_compatible_local":
                try:
                    from ..service_manager import (
                        _acquire_managed_local_runtime_consumer_for_route,
                    )
                    consumer_lease = _acquire_managed_local_runtime_consumer_for_route(
                        runtime_config,
                        provider=effective_provider,
                        model=str(model),
                        consumer="group",
                    )
                except Exception:
                    # A conflicting managed local consumer must fail the group
                    # turn before native transport can issue a raw request.
                    raise
            try:
                result = await run_native_agent_once(
                    agent,
                    user_input,
                    api_key=transport.get("api_key"),
                    base_url=transport.get("base_url"),
                    default_headers=transport.get("default_headers"),
                    provider_label=effective_provider,
                    config=runtime_config,
                )
                # NativeRunResult currently carries the provider on the runner,
                # not on the result object.  Keep compatibility with adapters that
                # expose their actual label while retaining the transport label as
                # the authoritative fallback.
                actual_provider = (
                    getattr(result, "provider_label", None)
                    or getattr(result, "provider", None)
                    or effective_provider
                )
                self._persist_usage_records(
                    char_data,
                    getattr(result, "usage_records", None),
                    provider=str(actual_provider).strip().lower() or effective_provider,
                    model=str(model),
                    started_at=started_at,
                )
                return result.final_output
            finally:
                if consumer_lease is not None:
                    consumer_lease.release()
        except Exception as e:
            logger.error(f"グループチャットLLM呼び出し失敗: {e}")
            self.failed_speakers.add(char_data.get("slug") or "")
            return group_response_failure_text(
                char_data.get("name", "???"), e, provider=provider_hint
            )
