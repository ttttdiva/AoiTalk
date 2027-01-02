"""Authenticated owner-only Vellium 49be0c0 chat routes (server/routes/chats.ts).

Regenerate, branches, JSON export, compress and the scene state of an AoiTalk
conversation (services/character_engine/chats.py). A branch is a conversation of
the same fork family, so ``branchId`` is a conversation ID.
"""

from __future__ import annotations

from inspect import isawaitable
import json
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..services.character_engine import chats, next_turn
from ..services.character_engine.store import EngineError
from .operations import Application, Depends, Query
from .router_helpers import cookie_auth_dependency


class BranchRename(BaseModel):
    name: Any = None


class CompressRequest(BaseModel):
    branchId: Any = None


class NextTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    character: str = Field(min_length=1, max_length=200)
    # One turn of the automatic conversation between the characters.
    auto: bool = False


class SceneState(BaseModel):
    """rp.ts scene state. The chat mode stays in the character-engine policy."""

    model_config = ConfigDict(extra="forbid")
    mood: str = Field(default="neutral", max_length=500)
    pacing: Literal["slow", "balanced", "fast"] = "balanced"
    intensity: float = Field(default=0.5, ge=0, le=1)
    variables: dict[Annotated[str, Field(min_length=1, max_length=64)], Annotated[str, Field(max_length=500)]] = Field(
        default_factory=dict, max_length=64)


def _disposition(filename: str) -> str:
    fallback = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in filename)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


def register_character_chat_routes(app: Application, server: Any):
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)
    prefix = "/api/conversations/{session_id}"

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

    @app.post(prefix + "/regenerate", operation_id="regenerate_chat_reply")
    async def regenerate(session_id: UUID, user: str = Depends(actor)):
        """Set the tail reply aside as a variant and return the user turn to answer again."""
        return private(await run(chats.regenerate(user, session_id)))

    @app.get(prefix + "/next-turn", operation_id="list_next_chat_speakers")
    async def speakers(session_id: UUID, user: str = Depends(actor)):
        return private({"characters": await run(next_turn.order(user, session_id))})

    @app.post(prefix + "/next-turn", operation_id="speak_next_chat_turn")
    async def speak_next(session_id: UUID, payload: NextTurn, user: str = Depends(actor)):
        """A group character speaks without a new user message."""
        return private({"message": await run(next_turn.speak(
            user, session_id, payload.character, server.config, auto=payload.auto))})

    @app.get(prefix + "/branches", operation_id="list_chat_branches")
    async def branches(session_id: UUID, user: str = Depends(actor)):
        return private(await run(chats.list_branches(user, session_id)))

    @app.patch(prefix + "/branches/{branch_id}", operation_id="rename_chat_branch")
    async def rename(session_id: UUID, branch_id: UUID, payload: BranchRename, user: str = Depends(actor)):
        return private(await run(chats.rename_branch(user, session_id, branch_id, payload.name)))

    @app.delete(prefix + "/branches/{branch_id}", operation_id="delete_chat_branch")
    async def delete(session_id: UUID, branch_id: UUID, user: str = Depends(actor)):
        return private(await run(chats.delete_branch(user, session_id, branch_id)))

    @app.get(prefix + "/export/json", operation_id="export_chat_json")
    async def export(session_id: UUID, branchId: str = Query(default="", max_length=100),
                     user: str = Depends(actor)):
        result = await run(chats.export_chat(user, session_id, branchId.strip() or None))
        return Response(json.dumps(result["payload"], ensure_ascii=False, indent=2) + "\n",
                        media_type="application/json; charset=utf-8",
                        headers={"Content-Disposition": _disposition(result["filename"]),
                                 "Cache-Control": "private, no-store"})

    @app.post(prefix + "/compress", operation_id="compress_chat")
    async def compress(session_id: UUID, payload: CompressRequest, user: str = Depends(actor)):
        return private(await run(chats.compress(user, session_id, payload.model_dump(), server.config)))

    @app.get(prefix + "/scene-state", operation_id="get_chat_scene_state")
    async def scene(session_id: UUID, user: str = Depends(actor)):
        return private(await run(chats.get_scene(user, session_id)))

    @app.put(prefix + "/scene-state", operation_id="update_chat_scene_state")
    async def update_scene(session_id: UUID, payload: SceneState, user: str = Depends(actor)):
        return private(await run(chats.put_scene(user, session_id, payload.model_dump())))
