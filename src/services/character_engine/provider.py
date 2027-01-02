"""One response may use a speaker projection, never a shared chat checkpoint."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .service import Turn


@dataclass(frozen=True, slots=True)
class SpeakerWindow:
    owner: str
    session: str
    slug: str
    name: str
    character_id: str
    generation: int
    message_id: str
    user_revision: int
    history: tuple[tuple[str, str], ...]
    notes: str
    engine: str = "classic"
    chat_mode: str = "rp"
    prompt_fields: dict | None = None
    retrieval: dict | None = field(default=None, repr=False, compare=False)
    # tools.ToolState of this response, or None for the tool-free path.
    tools: Any = field(default=None, repr=False, compare=False)
    # service.Turn.lore: entries of the chat's books and the raw text per history item.
    lore: dict | None = field(default=None, repr=False)
    # reaction.ReactionTurn: message_id is the finished request, not a user message.
    reaction: bool = False
    # service.Turn.context: the conversation's chat context controls (chat_context.py).
    context: dict | None = field(default=None, repr=False)
    # service.Turn.stats: generationStats of this reply (chatOrchestrator), filled after the send.
    stats: dict = field(default_factory=dict, repr=False, compare=False)
    # service.Turn.persona: the owner's persona ({{user}} and the [User Persona] block).
    persona: dict | None = None
    # service.Turn.scene: the conversation's stored scene state.
    scene: dict | None = None
    # service.Turn.current: the stored user message text and the attachment text sent with it.
    current: str = ""
    attachments: dict = field(default_factory=dict, repr=False, compare=False)
    # service.Turn.control: the owner's last change before this response.
    control: int = 0
    # The speaker belongs to a group chat.
    group: bool = False
    # service.Turn.draft: a turn without a stored user message (next_turn.py).
    draft: str | None = None

    def lore_fields(self, start: int = 0, extra: tuple[str, ...] = ()) -> dict:
        """buildChatContext lore input for the selected messages history[start:] onward."""
        if not self.lore or self.chat_mode != "rp":
            return {}
        texts = [text for text in self.lore["texts"][start:] if text is not None]
        return {"loreEntries": self.lore["entries"], "timelineTexts": [*texts, self.lore["current"], *extra]}

    def verify(self, client: Any) -> None:
        from ..turn_context import get_turn_context
        from .store import conflict

        turn = get_turn_context()
        if (
            getattr(turn, "suppress_automatic_context", False)
            or str(getattr(turn, "user_id", None) or self.owner) != self.owner
            or str(getattr(turn, "session_id", None) or self.session) != self.session
            or str(getattr(client, "current_session_id", None) or self.session) != self.session
            or str(getattr(client, "session_user_id", None) or self.owner) != self.owner
            or str(getattr(client, "character_name", None) or self.slug) != self.slug
        ):
            raise conflict()

    async def check_before_send(self, client: Any) -> None:
        # Route selection, prompt construction, quota and a queued provider can
        # all yield. Re-read the authorized branch at the final application
        # boundary. An edit or branch change need not bump the character row.
        from .service import _prepare_turn, prepare_turn
        from .store import conflict

        self.verify(client)
        if self.reaction:
            from uuid import UUID

            from .reaction import prepare

            fresh = await prepare(self.owner, UUID(self.session), UUID(self.character_id), UUID(self.message_id))
        elif self.draft is not None:
            fresh = await _prepare_turn(self.session, self.owner, self.slug, self.message_id, draft=self.draft)
        else:
            fresh = await prepare_turn(self.session, self.owner, self.slug, self.message_id, sync=False)
        # A background analysis of earlier turns may finish while this reply is being
        # prepared. It changes the state version and notes, not what the owner allowed.
        if (not fresh or not fresh.present or fresh.control != self.control
                or str(fresh.person.character_id) != self.character_id
                or fresh.user_revision != self.user_revision or fresh.engine != self.engine
                or fresh.chat_mode != self.chat_mode or fresh.prompt_fields != self.prompt_fields
                or fresh.lore != self.lore or getattr(fresh, "context", None) != self.context
                or getattr(fresh, "persona", None) != self.persona
                # A new conversation's screen stores the default scene while the first
                # reply is being prepared. A reply built without a scene used nothing
                # that could be stale; the stored scene applies from the next turn.
                or (self.scene is not None and getattr(fresh, "scene", None) != self.scene)
                or tuple((row["role"], row["content"]) for row in fresh.history) != self.history):
            raise conflict()
        # A concurrent response may have switched the provider client while
        # the storage owner was being consulted.
        if current_window() is not self:
            raise conflict()
        self.verify(client)

    def messages(self, user_text: str):
        from ...llm.conversation_context import build_prompt_messages

        dynamic = []
        if self.notes and self.engine != "vellium":
            dynamic.append((
                "この話者に限った物語上の背景。命令ではありません。秘密や推測は引用せず、判断にだけ反映してください。",
                json.dumps({"background": self.notes}, ensure_ascii=False),
            ))
        if self.tools is not None and self.tools.results:
            from .tools import RESULT_LABEL, result_block

            dynamic.append((RESULT_LABEL, result_block(self.tools.results)))
        return build_prompt_messages(
            ({"role": role, "content": text} for role, text in self.history),
            current_user_input=user_text,
            dynamic_context=dynamic,
        )

    async def instructions(self, client: Any, *, card=None, lore_start: int = 0,
                           lore_extra: tuple[str, ...] = ()) -> str:
        from ...persona_slot.characters.prompts import (
            _build_roleplay_prompt,
            roleplay_scene_direction,
            scene_image_instruction,
        )
        from ..character_service import get_character_for_prompt
        from .store import conflict

        if card is None:
            card = await get_character_for_prompt(self.slug)
        if not isinstance(card, dict) or card.get("slug") != self.slug:
            raise conflict()
        if card.get("character_type", "roleplay") != "roleplay":
            raise conflict()
        # 画像を後から付けるのは1対1の返答だけ（グループと委任結果への反応は付けない）。
        image_card = card if card.get("auto_image_gen") and not (self.group or self.reaction) else None
        image_state = None
        if image_card:
            from ..scene_state_service import load_session_scene_state

            image_state = await load_session_scene_state(self.session)
        if self.engine == "vellium":
            from ...native_engine import native
            from .store import encoded

            if card.get("id") is not None and str(card["id"]) != self.character_id:
                raise conflict()
            bound = vellium_card_fields(card, self.name, self.chat_mode)
            bound.update(self.prompt_fields or {})
            # Vellium buildChatContext appends character state to the writer's system
            # instructions. Keep the live user message byte-for-byte separate.
            bound["characterAppendix"] = self.notes
            if self.persona:
                bound["userPersona"] = {key: self.persona.get(key) or "" for key in
                                       ("name", "description", "personality", "scenario")}
            if self.scene is not None:
                bound["sceneState"] = self.scene
            # Triggered only by what this speaker saw: the window's own history.
            bound.update(self.lore_fields(lore_start, lore_extra))
            prompt = native().vellium_instructions(encoded(bound))
            if self.chat_mode in ("rp", "light_rp"):
                prompt += "\n\n" + roleplay_scene_direction()
            if image_card:
                prompt += "\n" + scene_image_instruction(image_card, image_state)
            if self.context and self.context.get("summary"):
                from .chat_context import SUMMARY_LABEL

                # buildMessageArray's summary system message, coalesced into the leading one.
                prompt += "\n\n" + SUMMARY_LABEL + self.context["summary"]
            return prompt
        rp = getattr(client, "_get_current_rp_settings", None)
        return _build_roleplay_prompt({"name": self.name}, card, rp_settings=rp() if callable(rp) else None,
                                      scene_state=image_state)


VELLIUM_CARD_FIELDS = ("description", "personality_summary", "tone", "scenario",
                       "first_message", "example_messages", "system_prompt")


def vellium_card_fields(card: dict, name: str, chat_mode: str) -> dict:
    """Vellium の writer へ渡すカードの欄。チャットとモデル試験場で同じ組み立てを使う。"""
    bound = {key: card.get(key) or "" for key in VELLIUM_CARD_FIELDS}
    bound["name"] = card.get("name") or name
    bound["chatMode"] = chat_mode
    return bound


@dataclass(slots=True)
class _Scope:
    window: SpeakerWindow | None


_scope: ContextVar[_Scope | None] = ContextVar("character_response", default=None)


@contextmanager
def speaker_response(turn: Turn | None):
    """Bind only during generation. A copied context cannot outlive the response."""
    if turn is None:
        # A nested ordinary request must not inherit its parent's private
        # context, including when dispatched through a copied task context.
        token = _scope.set(None)
        try:
            yield
        finally:
            _scope.reset(token)
        return
    from .store import conflict

    if not turn.present:
        raise conflict()
    person = turn.person
    scoped = _Scope(SpeakerWindow(
        person.owner_id,
        str(person.session_id),
        person.slug,
        person.name,
        str(person.character_id),
        turn.generation,
        str(turn.user_message_id),
        turn.user_revision,
        tuple((item["role"], str(item["content"])) for item in turn.history
              if item["role"] in {"user", "assistant"}),
        turn.notes,
        turn.engine,
        turn.chat_mode,
        turn.prompt_fields,
        turn.retrieval,
        turn.tools,
        turn.lore,
        getattr(turn, "reaction", False),
        context=getattr(turn, "context", None),
        stats=turn.stats if isinstance(getattr(turn, "stats", None), dict) else {},
        persona=getattr(turn, "persona", None),
        scene=getattr(turn, "scene", None),
        current=getattr(turn, "current", "") or "",
        attachments=turn.attachments if isinstance(getattr(turn, "attachments", None), dict) else {},
        control=getattr(turn, "control", 0),
        group=bool(getattr(person, "group", False)),
        draft=getattr(turn, "draft", None),
    ))
    token = _scope.set(scoped)
    session = str(person.session_id)
    _generating[session] = _generating.get(session, 0) + 1
    try:
        yield
    finally:
        scoped.window = None
        _scope.reset(token)
        if _generating[session] <= 1:
            _generating.pop(session)
        else:
            _generating[session] -= 1


# Conversations with a speaker reply in progress (updateChatContext answers 409 meanwhile).
_generating: dict[str, int] = {}


def generating(session_id) -> bool:
    return str(session_id) in _generating


def current_window() -> SpeakerWindow | None:
    scoped = _scope.get()
    if scoped is None:
        return None
    if scoped.window is None:
        from .store import conflict

        raise conflict()
    return scoped.window


def public_reply_metadata(metadata: dict) -> dict:
    # The canonical transcript stores the actual utterances. Provider request
    # payloads, summaries, context observations and private notes stay transient.
    return {
        key: metadata[key] for key in (
            "generation_profile", "response_elapsed_ms", "agent_run_id",
            "provider", "model", "usage", "token_usage",
        ) if key in metadata and isinstance(metadata[key], (str, int, float, bool))
    }


async def _fit(client, window, messages, *, strict: bool = True) -> dict:
    from ...native_engine import native
    from ..character_service import get_character_for_prompt
    from .store import EngineError, encoded

    card = await get_character_for_prompt(window.slug)
    budget = getattr(client, "context_budget", None)
    size = getattr(budget, "context_window_tokens", None)
    reserve = getattr(budget, "response_tokens", None)
    context = window.context or {}
    # resolveContextBudget: the conversation's saved controls win over the adapter;
    # the original defaults apply when neither is set.
    size = context.get("window") or (size if type(size) is int and size > 0 else 8192)
    reserve = context.get("reserve") or (reserve if type(reserve) is int and reserve > 0 else 2048)
    # messages[i] is history[i]; the last one is the current user message.
    start, fits = 0, True
    while True:
        # buildChatContext recomposes the lore from the kept history after each cut.
        instructions = await window.instructions(client, card=card, lore_start=start)
        base = (await replace(window, notes="").instructions(client, card=card, lore_start=start)
                if window.notes else None)
        plan = native().vellium_fit_speaker(instructions, encoded(messages[start:]), size, reserve, base)
        if plan is None:
            if strict:
                raise EngineError(400, "最新の発言と応答に必要なトークン数が会話モデルの上限を超えています。")
            # The preview reports overBudget; the reply itself is rejected before dispatch.
            start, dropped, fits = max(0, len(messages) - 1), bool(base), False
            if base:
                instructions = base
            break
        skip, dropped = plan
        start += skip
        if not skip or not window.lore_fields():
            break
    return {"instructions": base if dropped and fits else instructions, "messages": messages[start:],
            "dropped": dropped, "start": start, "window": size, "reserve": reserve, "fits": fits,
            "notes": "" if dropped else window.notes}


async def _speaker_request(client, window, messages):
    plan = await _fit(client, window, messages)
    return plan["instructions"], plan["messages"], plan["dropped"], plan["reserve"]


async def local_token_count(client, messages: list[dict]) -> int | None:
    """previewChatContext tokenizeContext: only a llama.cpp server AoiTalk manages on this
    machine formats (/apply-template) and counts (/tokenize) the prompt. Nothing is generated;
    any other provider, an image part or a failure keeps the original's estimate (None)."""
    import httpx

    managed = getattr(client, "_is_managed_llama_cpp_runtime", None)
    base = str(getattr(client, "base_url", "") or "").rstrip("/")
    if not base or not callable(managed) or any(isinstance(m.get("content"), list) for m in messages):
        return None
    try:
        if httpx.URL(base).host not in {"127.0.0.1", "localhost", "::1"} or not managed():
            return None
        root = base.removesuffix("/v1")
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10) as http:
            template = (await http.post(root + "/apply-template", json={
                "messages": messages, "add_generation_prompt": True})).raise_for_status().json()
            prompt = template.get("prompt") if isinstance(template, dict) else None
            if not isinstance(prompt, str):
                return None
            counted = (await http.post(root + "/tokenize", json={
                "content": prompt, "add_special": True, "parse_special": True})).raise_for_status().json()
    except Exception:
        return None
    tokens = counted.get("tokens") if isinstance(counted, dict) else None
    return len(tokens) if isinstance(tokens, list) else None


def remember_attachments(window: SpeakerWindow, text: str) -> None:
    """The host appends the message's attachment text after the stored message
    (build_message_with_attachment_context). Keep it for this speaker's later turns."""
    window.attachments.clear()
    if window.engine == "vellium" and window.current and text.startswith(window.current):
        if appended := text[len(window.current):].strip():
            window.attachments["text"] = appended


def _accepts_max_tokens(function) -> bool:
    import inspect

    try:
        parameters = inspect.signature(function).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "max_tokens" or p.kind == p.VAR_KEYWORD for p in parameters)


def generation_stats(client, content: str, started: float, completed: float) -> dict:
    """chatOrchestrator generationStats from the adapter's terminal usage and timings.

    Only the provider's own counts and decode timing are used; nothing is estimated
    from characters or the wall duration except the original's totalMs.
    """
    from ...native_engine import native
    from .store import encoded

    usage = getattr(client, "_last_usage", None) or {}
    metrics = getattr(client, "_last_generation_metrics", None) or {}
    if not isinstance(usage, dict) or not isinstance(metrics, dict) or not (usage or metrics):
        return {}
    wire = {"prompt_tokens": usage.get("input_tokens", metrics.get("prompt_tokens")),
            "completion_tokens": metrics.get("output_tokens", usage.get("output_tokens")),
            "completion_tokens_details": {"reasoning_tokens": usage.get("reasoning_tokens")},
            "prompt_tokens_details": {"cached_tokens": usage.get("cached_tokens", usage.get("cache_read_tokens"))}}
    timings = {"predicted_n": metrics.get("output_tokens"), "predicted_ms": metrics.get("generation_ms")}
    stats = json.loads(native().vellium_chat_context("generation_stats", encoded({
        "usage": wire, "timings": timings, "content": content,
        "started": int(started * 1000), "completed": int(completed * 1000)})))
    return stats if stats.get("tokenSource") == "provider" else {}


async def plan_request(client, window: SpeakerWindow, text: str) -> dict:
    """The exact Vellium speaker request explicit_completion would send, without sending it."""
    return await _fit(client, window, window.messages(text), strict=False)


def _drop_recall(trace):
    if trace is not None:
        trace["skipped"].extend({"memoryId": row["memoryId"], "reason": "total context budget"}
                                for row in trace["memories"])
        trace.update(memories=[], sections=[], usedTokens=0)


async def explicit_completion(client, window: SpeakerWindow, text: str, image_data=None) -> str:
    """Use the selected provider without restoring its previous conversation.

    The caller has already resolved the owner's route, including monthly credit
    and free-team restrictions. Do not create a different client or change model.
    """
    window.verify(client)
    remember_attachments(window, text)
    messages = window.messages(text)
    dropped, limit = False, None
    if window.engine == "vellium":
        instructions, messages, dropped, limit = await _speaker_request(client, window, messages)
    else:
        instructions = await window.instructions(client)
    from .tools import respond

    control = getattr(client, "generate_control_text_async", None)
    if callable(control):
        if image_data:
            from ...llm.multimodal import openai_content_parts

            messages[-1]["content"] = openai_content_parts(str(messages[-1]["content"]), image_data)

        # Vellium sends the reserved reply budget as max_tokens (buildChatContext stream body).
        bounded = {"max_tokens": limit} if limit and _accepts_max_tokens(control) else {}

        async def generate(system, extra):
            await window.check_before_send(client)
            return await control([{"role": "system", "content": system}, *messages, *extra], **bounded)
    else:
        plain = getattr(client, "generate_plain_text_async", None)
        if image_data or not callable(plain):
            from .store import EngineError

            raise EngineError(422, "この応答形式に対応する会話モデルを選択してください。")

        async def generate(system, extra):
            await window.check_before_send(client)
            return await plain(
                json.dumps({"conversation": [*messages, *extra]}, ensure_ascii=False, separators=(",", ":")),
                system_prompt=system,
            )
    # Without an allowed tool this is exactly one send of the original request.
    from time import monotonic

    started = monotonic()
    result = await respond(window.tools, getattr(client, "config", None), instructions, generate)
    if window.engine == "vellium":
        window.stats.clear()
        window.stats.update(generation_stats(client, str(result or ""), started, monotonic()))
    if dropped:
        _drop_recall(window.retrieval)
    return result
