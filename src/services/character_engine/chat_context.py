"""Vellium 49be0c0 chat context for a Vellium conversation (server/modules/chat/
contextHandlers.ts, contextConfig.ts, contextBudget.ts, replySuggestions.ts).

AoiTalk's Vellium branch is the conversation: edits and regenerations are sibling
paths of one conversation and forkBranch is a conversation fork. ``branchId`` is
therefore the conversation ID. The controls (excluded messages, summary,
maxMessages, maxOutputTokens, contextWindowSize, includeReasoning) are normalized
and validated by the native port and applied to the speaker's reply. The
preview assembles the same request as the reply without storing a message or
calling a model. Without a saved window the original defaults apply (8192 / 2048);
the reply additionally honors a window reported by a local runtime client.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, ForeignKey, String, Text, Uuid, or_, select

from ...memory.models import Base
from ...memory.models import ConversationMessage as Message
from ...memory.models import ConversationSession as Session
from ...native_engine import native
from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .models import utc_now
from .store import EngineError, accepted, encoded, subjects

SUMMARY_LABEL = ("[Previous context summary]\nUse this as soft memory. "
                 "Prefer recent visible messages when conflicts appear.\n")
_STATUS = {400: "文脈の設定を確認してください。", 404: "会話の枝が見つかりません。",
           409: "応答の生成が終わってから変更してください。"}


class SessionContext(Base):
    __tablename__ = "character_session_contexts"

    session_id = Column(Uuid, ForeignKey("conversation_sessions.id", ondelete="CASCADE"), primary_key=True)
    owner_id = Column(String(128), nullable=False)
    config = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_session_context/{self.owner_id}/{self.session_id}"


class ChatPreferences(Base):
    __tablename__ = "character_chat_preferences"

    owner_id = Column(String(128), primary_key=True)
    config = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_chat_preferences/{self.owner_id}"


def _read(row) -> dict:
    if row is None:
        return {}
    value = decrypt_json_value_if_needed(row.config, aad=row.key)
    return dict(value.get("config") or {}) if isinstance(value, dict) else {}


def _write(row, value: dict) -> None:
    # Wrap: field_crypto leaves an empty object unencrypted.
    row.config = encrypt_json_value({"config": value}, aad=row.key)
    row.updated_at = utc_now()


def call(op: str, value: Any) -> Any:
    result = json.loads(native().vellium_chat_context(op, encoded(value)))
    if isinstance(result, dict) and set(result) == {"status"}:
        raise EngineError(result["status"], _STATUS.get(result["status"], "要求を処理できません。"))
    return result


async def _db():
    from . import service

    return await service.get_db_session()


async def load(db, session_id: UUID) -> dict:
    return _read(await db.get(SessionContext, session_id))


def _authorize(session_id: UUID, requested: Any) -> str:
    call("authorize", {"chat": str(session_id), "branch": str(session_id), "requested": requested})
    return str(session_id)


async def _owner(db, actor: str, session_id: UUID, *, write: bool = False):
    people = await subjects(db, session_id, actor, write=write)
    return people


async def _timeline(db, session_id: UUID) -> list[dict]:
    rows = (await db.scalars(select(Message).where(
        Message.session_id == session_id, Message.deleted_at.is_(None),
        or_(Message.is_active_branch.is_(True), Message.is_active_branch.is_(None)),
        Message.role.in_(["user", "assistant"]),
    ).order_by(Message.created_at, Message.id))).all()
    return [row for row in rows if accepted(row)]


def _row(row: Message) -> dict:
    return {"id": str(row.id), "role": row.role, "content": row.content,
            "characterName": row.sender_display_name or (row.message_metadata or {}).get("character_name") or ""}


async def configure(actor: str, session_id: UUID, body: dict) -> dict:
    """contextHandlers.ts updateChatContext."""
    from .provider import generating

    async with await _db() as db, db.begin():
        await _owner(db, actor, session_id, write=True)
        requested = body.get("branchId")
        _authorize(session_id, requested)
        row = await db.get(SessionContext, session_id, with_for_update=True)
        timeline = [_row(item) for item in await _timeline(db, session_id)]
        config = call("configure", {
            "chat": str(session_id), "branch": str(session_id), "timeline": timeline,
            "config": _read(row), "patch": body.get("config") if isinstance(body.get("config"), dict) else {},
            "reset": body.get("reset") is True, "generating": generating(session_id),
        })["config"]
        if row is None:
            row = SessionContext(session_id=session_id, owner_id=actor)
            db.add(row)
        _write(row, config)
    return {"config": config}


async def budget(actor: str, session_id: UUID, requested: Any) -> dict:
    """contextHandlers.ts getChatContextBudget: storage reads only."""
    async with await _db() as db:
        await _owner(db, actor, session_id)
        _authorize(session_id, requested)
        config = await load(db, session_id)
    return call("budget", {"chat": str(session_id), "branch": str(session_id), "config": config, "settings": {}})


async def select_dialogue(db, session_id: UUID, dialogue: list, current: str, visible: list[str], *,
                          before: Message | None) -> tuple[list, dict]:
    """buildChatContext's exclusion, maxMessages and tail budget over the speaker's rows."""
    config = await load(db, session_id)
    every = [str(row.id) for row in await _timeline(db, session_id)
             if before is None or (row.id != before.id and row.created_at is not None
                                   and before.created_at is not None and row.created_at <= before.created_at)]
    seen = set(visible)
    saved = str(config.get("summary") or "")
    # Shared summaries have no per-message provenance: only a speaker who saw every row may use one.
    summary = saved if all(key in seen for key in every) else ""
    limits = call("budget", {"chat": str(session_id), "branch": str(session_id), "config": config, "settings": {}})
    chosen = call("select", {"rows": [_row(row) for row in dialogue], "current": current, "config": config,
                             "settings": {}, "window": limits["contextWindowSize"], "summary": summary})
    kept = set(chosen["selected"])
    return [row for row in dialogue if str(row.id) in kept], {
        "config": chosen["config"], "saved_summary": saved, "summary": summary,
        "history": chosen["history"], "maxMessages": chosen["maxMessages"],
        "includeReasoning": chosen["includeReasoning"],
        "window": config.get("contextWindowSize"), "reserve": config.get("maxOutputTokens"),
        "defaults": limits,
    }


async def copy_for_fork(db, source, forked, pairs) -> None:
    """forkBranch: the copied prefix keeps the controls; a later summary is dropped."""
    row = await db.get(SessionContext, source.id)
    if row is None or not pairs or row.owner_id != str(forked.user_id):
        return
    timeline = [{**_row(item), "deleted": False} for item in await _timeline(db, source.id)]
    ids = {str(old.id): str(new.id) for old, new in pairs}
    copied = set(ids)
    # The fork prefix is the copied ancestry; rows outside it are the source's later history.
    prefix = [item for item in timeline if item["id"] in copied]
    later = [item for item in timeline if item["id"] not in copied]
    parent = str(pairs[-1][0].id)
    config = call("fork", {"chat": str(source.id), "branch": str(source.id), "timeline": [*prefix, *later],
                           "config": _read(row), "parent": parent, "branch_id": str(forked.id),
                           "ids": {key: value for key, value in ids.items() if key in {i["id"] for i in prefix}}})["config"]
    twin = SessionContext(session_id=forked.id, owner_id=str(forked.user_id))
    _write(twin, config)
    db.add(twin)


async def _local_tokens(config: Any, owner: str, session_id: UUID, messages: list[dict]) -> int | None:
    """The conversation's own response route, as an ordinary turn resolves it, only when it is
    AoiTalk's local OpenAI-compatible runtime. The client is ephemeral and never generates."""
    if config is None:
        return None
    import asyncio

    from ...llm.manager import create_llm_client_for_target
    from ..model_roles_service import resolve_execution_main_route
    from ..session_llm_generation import cleanup_ephemeral_llm_client
    from ..session_llm_runtime import bind_session_llm_runtime_from_context, reset_session_llm_runtime
    from .provider import local_token_count
    from .reaction import _session_context

    try:
        route = resolve_execution_main_route(config)
    except Exception:
        return None
    provider_name = str(route.get("provider") or "").strip().lower() if isinstance(route, dict) else ""
    if provider_name != "openai_compatible_local":
        return None
    binding = bind_session_llm_runtime_from_context(
        await _session_context(session_id), user_id=owner, session_id=str(session_id), config=config)
    client = None
    try:
        client = await asyncio.to_thread(
            create_llm_client_for_target, config, provider=provider_name,
            model=str(route.get("model") or "").strip(), provider_options={"ephemeral_session_client": True})
        return await local_token_count(client, messages)
    except Exception:
        return None
    finally:
        reset_session_llm_runtime(binding)
        if client is not None:
            await cleanup_ephemeral_llm_client(client)


async def preview(actor: str, session_id: UUID, body: dict, config: Any = None) -> dict:
    """contextHandlers.ts previewChatContext for the conversation's Vellium speaker."""
    from types import SimpleNamespace

    from ...assistant.chat_attachment_utils import build_message_with_attachment_context
    from . import provider, service

    draft = body.get("draft") if isinstance(body.get("draft"), str) else ""
    draft = draft[:100000]
    async with await _db() as db:
        people = await _owner(db, actor, session_id)
        _authorize(session_id, body.get("branchId"))
        roster = await db.scalar(select(Session.group_character_names).where(Session.id == session_id))
    if not people:
        raise EngineError(409, "Vellium が有効な話者の会話で利用できます。")
    person = people[0]
    if person.group:
        # previewChatContext: a group previews its first responder (selectFirstResponderByMention
        # over the roster order, else the first character).
        order = {slug: index for index, slug in enumerate(roster or [])}
        people = sorted(people, key=lambda item: order.get(item.slug, len(order)))
        chosen = call("first_responder", {"content": draft, "names": [item.name for item in people]})
        person = next((item for item in people if item.name == chosen), people[0])
    turn = await service._prepare_turn(str(session_id), actor, person.slug, str(uuid4()), draft=draft)
    if not turn or not turn.present or turn.engine != "vellium" or turn.context is None:
        raise EngineError(409, "Vellium が有効な話者の会話で利用できます。")
    from .recall import enrich

    # prepareCharacterContext purpose "preview": the recall of the reply, without the helper.
    turn = await enrich(turn, reaction=False)
    client = SimpleNamespace(current_session_id=str(session_id), session_user_id=actor,
                             character_name=person.slug, context_budget=None)
    with provider.speaker_response(turn):
        window = provider.current_window()
        attached = body.get("attachment_context") if isinstance(body.get("attachment_context"), str) else ""
        current = "" if turn.absent else build_message_with_attachment_context(draft, attached[:100000])
        plan = await provider.plan_request(client, window, current)
    context = turn.context
    rows = plan["messages"]
    if turn.absent and rows and rows[-1] == {"role": "user", "content": ""}:
        rows = rows[:-1]  # An absent speaker's preview carries no draft.
    messages = [{"role": "system", "content": plan["instructions"]}, *rows]
    hints = []
    if turn.persona:
        user = (turn.persona.get("name") or "").strip() or "User"
        if block := call("persona", {"persona": turn.persona, "user": user}):
            hints.append(["persona", block])
    if plan["notes"]:
        hints.append(["characterState", plan["notes"]])
    if context["summary"]:
        hints.append(["summary", SUMMARY_LABEL + context["summary"]])
    # Attachment texts inside the dialogue: the witnesses' stored copies and the draft's.
    files = [["attachments", text] for text in turn.attached if text]
    if not turn.absent and current != draft:
        files.append(["attachments", current[len(draft):].strip()])
    accounting = call("account", {"messages": messages, "hints": hints, "files": files})
    tokens = accounting["inputTokens"]
    size, reserve = plan["window"], plan["reserve"]
    counted = None if accounting["hasImages"] else await _local_tokens(config, actor, session_id, messages)
    if counted is not None:
        tokens = counted
    dropped = {key for key in (context.get("ids") or [])[:plan["start"]] if key}
    history = [{**row, "included": row["included"] and row["id"] not in dropped} for row in context["history"]]
    config = dict(context["config"])
    if context["saved_summary"] != context["summary"]:
        config["summary"] = context["saved_summary"]
    return {
        "branchId": str(session_id), "model": None, "config": config, "characterName": person.name,
        "effective": {"contextWindowSize": size, "maxMessages": context["maxMessages"],
                      "includeReasoning": context["includeReasoning"], "summary": context["summary"]},
        "inputTokens": tokens, "reservedOutputTokens": reserve,
        "availableTokens": max(0, size - tokens - reserve), "overBudget": tokens + reserve > size,
        "countSource": "estimate" if counted is None else "tokenizer", "sections": accounting["sections"],
        "history": history,
        "messages": messages, "hasImages": accounting["hasImages"], "hasTools": False,
        **({"lastGeneration": last} if (last := await _last_generation(session_id)) else {}),
    }


async def _last_generation(session_id: UUID) -> dict | None:
    """previewChatContext lastGeneration: the newest reply of the branch with generationStats."""
    async with await _db() as db:
        for row in reversed(await _timeline(db, session_id)):
            stats = (row.message_metadata or {}).get("generation_stats") if row.role == "assistant" else None
            if isinstance(stats, dict):
                return stats
    return None


async def preferences(actor: str, patch: dict | None = None) -> dict:
    """settings.ts homeCharacterSuggestionsEnabled / replySuggestionsEnabled, both off by default."""
    async with await _db() as db, db.begin():
        row = await db.get(ChatPreferences, actor, with_for_update=patch is not None)
        current = _read(row)
        values = call("suggestion_settings", {"current": current, "patch": patch or {}})
        if patch is not None:
            if row is None:
                row = ChatPreferences(owner_id=actor)
                db.add(row)
            _write(row, values)
    return values


async def suggest(actor: str, session_id: UUID, body: dict, config: Any) -> dict:
    """replySuggestions.ts suggestReplies with the owner's summarize route (no paid fallback)."""
    from . import analysis

    settings = await preferences(actor)
    if not settings["replySuggestionsEnabled"]:
        raise EngineError(409, "返信候補は無効です。")
    async with await _db() as db:
        await _owner(db, actor, session_id)
        _authorize(session_id, body.get("branchId"))
        timeline = [_row(row) for row in await _timeline(db, session_id)]
    try:
        route = analysis.analysis_route(config)
    except EngineError:
        route = None
    plan = call("plan_suggestions", {
        "settings": {**settings, "activeModel": (route or {}).get("model") or "",
                     "activeProviderId": (route or {}).get("provider") or ""},
        "provider": route or {}, "local": True, "timeline": timeline,
        "user": str(body.get("userName") or ""),
    })
    if isinstance(plan.get("suggestions"), list):
        return {"messageId": plan["messageId"], "suggestions": plan["suggestions"]}
    from ...llm.text_records import read_records

    def read(answer):
        rows = read_records(answer, ("reply", "返信"), job="character.suggestions")
        suggestions = call("parse_suggestions", {"raw": "\n".join(value for _, value in rows)})
        if not suggestions:
            raise ValueError("no reply suggestions")
        return suggestions

    suggestions = await analysis.infer_records(config, route, plan["userPrompt"], owner=actor,
                                               system=plan["systemPrompt"], read=read,
                                               max_tokens=plan["samplerConfig"]["maxTokens"])
    return {"messageId": plan["messageId"], "suggestions": suggestions}
