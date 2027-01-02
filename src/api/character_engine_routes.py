"""Authenticated owner-only management of a character's subjective conversation state."""

from __future__ import annotations

from inspect import isawaitable
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from ..services.character_engine import chat_context, personas, service, touch
from ..services.character_engine.analysis import analyze
from ..services.character_engine.controls import CharacterControl
from ..services.character_engine.models import Policy
from ..services.character_engine.store import EngineError
from .operations import Application, Depends, Query
from .router_helpers import cookie_auth_dependency


class UserRelationship(BaseModel):
    stable: dict[str, float]
    momentary: dict[str, float]
    effective: dict[str, float]


class CompanionReaction(BaseModel):
    version: Literal[1]
    session_id: UUID
    character_id: UUID
    branch_id: str
    generation: int
    emotion: str | None
    strength: float | None
    mood: float | None
    values: dict[str, float] | None
    relationship: UserRelationship | None


class CompanionTouch(BaseModel):
    """One touch on the front screen and how the character reacted to it."""
    model_config = ConfigDict(extra="forbid")
    part: touch.Part
    reaction: touch.Reaction


class TouchReceipt(BaseModel):
    recorded: Literal[True]


class StateVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generation: int = Field(strict=True, ge=0)


class AnalysisOptions(StateVersion):
    backfill: bool = Field(default=False, strict=True)


class ObservationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: UUID
    revision: int = Field(strict=True, gt=0)
    pinned: bool | None = Field(default=None, strict=True)
    forgotten: bool | None = Field(default=None, strict=True)
    changes: list[dict[str, Any]] | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def single_operation(self):
        if sum(item is not None for item in (self.pinned, self.forgotten, self.changes)) != 1:
            raise ValueError("select one observation edit")
        return self


class StateUpdate(StateVersion):
    policy: Policy | None = None
    observation: ObservationEdit | None = None
    control: CharacterControl | None = None

    @model_validator(mode="after")
    def single_operation(self):
        if sum(v is not None for v in (self.policy, self.observation, self.control)) != 1:
            raise ValueError("select a policy or observation")
        return self


class ContextUpdate(BaseModel):
    """updateChatContext: the native port validates and normalizes the values."""
    branchId: Any = None
    config: Any = None
    reset: Any = None


class ContextPreview(BaseModel):
    branchId: Any = None
    draft: Any = None
    # The draft's attachment text, as the Web client sends it with a message.
    attachment_context: Any = None


class SuggestionRequest(BaseModel):
    branchId: Any = None
    userName: Any = None


class SuggestionPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    homeCharacterSuggestionsEnabled: bool | None = Field(default=None, strict=True)
    replySuggestionsEnabled: bool | None = Field(default=None, strict=True)


def register_character_engine_routes(app: Application, server: Any):
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)
    prefix = "/api/conversations/{session_id}/character-engine"

    async def actor(request: Request, _: None = Depends(require_auth)) -> str:
        identity = server._get_user_info_from_request(request)
        if isawaitable(identity):
            identity = await identity
        if not identity or not identity.get("id"):
            raise HTTPException(401, "認証が必要です。")
        return str(identity["id"])

    async def run(operation):
        try:
            return await operation
        except EngineError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    def private(data):
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/character-state-conversations", operation_id="list_character_state_conversations")
    async def character_conversations(
        character: str = Query(min_length=1, max_length=200), user: str = Depends(actor),
    ):
        return private(await run(service.character_conversations(user, character)))

    @app.get(prefix, operation_id="list_conversation_characters")
    async def characters(session_id: UUID, user: str = Depends(actor)):
        return private(await run(service.list_subjects(user, session_id)))

    @app.get(prefix + "/{character_id}", operation_id="get_character_engine")
    async def inspect_character(
        session_id: UUID, character_id: UUID, q: str = Query(default="", max_length=512),
        user: str = Depends(actor),
    ):
        return private(await run(service.view(user, session_id, character_id, query=q)))

    @app.get(prefix + "/{character_id}/companion", operation_id="get_character_companion",
             response_model=CompanionReaction)
    async def companion(session_id: UUID, character_id: UUID, user: str = Depends(actor)):
        data = await run(service.companion(user, session_id, character_id))
        return private(CompanionReaction.model_validate(data).model_dump(mode="json"))

    @app.post(prefix + "/{character_id}/touch", operation_id="record_character_touch",
              response_model=TouchReceipt)
    async def record_touch(session_id: UUID, character_id: UUID, payload: CompanionTouch, user: str = Depends(actor)):
        await run(touch.record(user, session_id, character_id, payload.part, payload.reaction))
        return private({"recorded": True})

    @app.put(prefix + "/{character_id}", operation_id="update_character_engine")
    async def update_character(session_id: UUID, character_id: UUID, payload: StateUpdate, user: str = Depends(actor)):
        if payload.control:
            await run(service.rebuild(user, session_id, character_id, payload.generation,
                                      control=payload.control.model_dump(exclude_none=True)))
        elif payload.policy:
            await run(service.configure(user, session_id, character_id, payload.generation, payload.policy))
        else:
            edit = payload.observation
            if not edit:
                raise HTTPException(422, "変更内容を確認してください。")
            await run(service.correct(
                user, session_id, character_id, payload.generation, edit.message_id, edit.revision,
                changes=edit.changes, pinned=edit.pinned, forgotten=edit.forgotten,
            ))
        return private(await run(service.view(user, session_id, character_id)))

    @app.post(prefix + "/{character_id}/rebuild", operation_id="rebuild_character_state")
    async def rebuild_character(session_id: UUID, character_id: UUID, payload: StateVersion, user: str = Depends(actor)):
        await run(service.rebuild(user, session_id, character_id, payload.generation))
        return private(await run(service.view(user, session_id, character_id)))

    @app.post(prefix + "/{character_id}/analysis", operation_id="analyze_character_state")
    async def analyze_character(session_id: UUID, character_id: UUID, payload: AnalysisOptions, user: str = Depends(actor)):
        await run(analyze(user, session_id, character_id, payload.generation, server.config, backfill=payload.backfill))
        return private(await run(service.view(user, session_id, character_id)))

    # Vellium chat context (contextHandlers.ts, replySuggestions.ts). branchId is the conversation.
    context = "/api/conversations/{session_id}"

    @app.patch(context + "/context", operation_id="update_chat_context")
    async def update_context(session_id: UUID, payload: ContextUpdate, user: str = Depends(actor)):
        return private(await run(chat_context.configure(user, session_id, payload.model_dump())))

    @app.post(context + "/context/preview", operation_id="preview_chat_context")
    async def preview_context(session_id: UUID, payload: ContextPreview, user: str = Depends(actor)):
        return private(await run(chat_context.preview(user, session_id, payload.model_dump(), server.config)))

    @app.get(context + "/context/budget", operation_id="get_chat_context_budget")
    async def context_budget(session_id: UUID, request: Request, user: str = Depends(actor)):
        values = request.query_params.getlist("branchId")
        requested = None if not values else values[0] if len(values) == 1 else values
        return private(await run(chat_context.budget(user, session_id, requested)))

    @app.post(context + "/reply-suggestions", operation_id="suggest_chat_replies")
    async def reply_suggestions(session_id: UUID, payload: SuggestionRequest, user: str = Depends(actor)):
        return private(await run(chat_context.suggest(user, session_id, payload.model_dump(), server.config)))

    # Vellium user personas (routes/personas.ts), owner-only, and each conversation's choice.
    @app.get("/api/character-personas", operation_id="list_user_personas")
    async def list_personas(user: str = Depends(actor)):
        return private(await run(personas.listing(user)))

    @app.post("/api/character-personas", operation_id="create_user_persona")
    async def create_persona(payload: personas.PersonaInput, user: str = Depends(actor)):
        return private(await run(personas.create(user, payload)))

    @app.put("/api/character-personas/{persona_id}", operation_id="update_user_persona")
    async def update_persona(persona_id: UUID, payload: personas.PersonaInput, user: str = Depends(actor)):
        return private(await run(personas.update(user, persona_id, payload)))

    @app.delete("/api/character-personas/{persona_id}", operation_id="delete_user_persona")
    async def delete_persona(persona_id: UUID, user: str = Depends(actor)):
        await run(personas.delete(user, persona_id))
        return private({"success": True})

    @app.get(context + "/persona", operation_id="get_chat_persona")
    async def chat_persona(session_id: UUID, user: str = Depends(actor)):
        return private(await run(personas.selection(user, session_id)))

    @app.put(context + "/persona", operation_id="update_chat_persona")
    async def choose_persona(session_id: UUID, payload: personas.PersonaChoice, user: str = Depends(actor)):
        return private(await run(personas.choose(user, session_id, payload)))

    @app.get("/api/character-chat/preferences", operation_id="get_chat_suggestion_preferences")
    async def suggestion_preferences(user: str = Depends(actor)):
        return private(await run(chat_context.preferences(user)))

    @app.patch("/api/character-chat/preferences", operation_id="update_chat_suggestion_preferences")
    async def update_suggestion_preferences(payload: SuggestionPreferences, user: str = Depends(actor)):
        return private(await run(chat_context.preferences(user, payload.model_dump(exclude_none=True))))
