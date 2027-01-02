"""Authenticated owner-only LoreBooks (Vellium 49be0c0 server/routes/lorebooks.ts and chats.ts).

Each person sees and edits only their own books, and can attach only them to their
own conversations. The translated copy route needs a translation model and is not
provided.
"""

from __future__ import annotations

from inspect import isawaitable
import json
import re
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..services.character_engine import lorebooks
from ..services.character_engine.store import EngineError
from .operations import Application, Depends
from .router_helpers import cookie_auth_dependency


class LoreBookEntry(BaseModel):
    """normalizeLoreBookEntries output (original camelCase keys)."""

    id: str
    name: str
    keys: list[str]
    secondaryKeys: list[str]
    content: str
    enabled: bool
    constant: bool
    selective: bool
    selectiveLogic: Literal["and", "or"]
    position: str
    insertionOrder: int


class LoreBook(BaseModel):
    id: UUID
    name: str
    description: str
    entries: list[LoreBookEntry]
    source_character_id: UUID | None
    created_at: str
    updated_at: str


# Raw entries: card arrays or SillyTavern dictionaries. The native port normalizes them.
RawEntries = list[dict[str, Any]] | dict[str, Any]


class LoreBookCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=20000)
    entries: RawEntries = Field(default_factory=list)
    source_character_id: UUID | None = None


class LoreBookUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=20000)
    entries: RawEntries | None = None
    source_character_id: UUID | None = None


class WorldInfoImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: dict[str, Any]


class SessionLoreBooks(BaseModel):
    lorebook_ids: list[str] = Field(max_length=64)


class LoreBookDeleted(BaseModel):
    ok: bool


_MAX_ENTRIES = 2000


def _filename(name: str) -> str:
    base = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|]+', "-", (name or "").strip())).strip("-") or "lorebook"
    filename = f"{base}_world_info.json"
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "-", filename.replace("\r", " ").replace("\n", " ")).strip()
    return (f'attachment; filename="{ascii_name or "lorebook_world_info.json"}"; '
            f"filename*=UTF-8''{quote(filename, safe='')}")


def _entries(raw: Any) -> Any:
    if raw is not None and len(raw) > _MAX_ENTRIES:
        raise HTTPException(422, f"エントリは {_MAX_ENTRIES} 件までです。")
    return raw


def register_character_lorebook_routes(app: Application, server: Any):
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)
    prefix = "/api/character-lorebooks"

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

    @app.get(prefix, operation_id="list_character_lorebooks", response_model=list[LoreBook])
    async def list_books(user: str = Depends(actor)):
        return private(await run(lorebooks.list_books(user)))

    @app.post(prefix, operation_id="create_character_lorebook", response_model=LoreBook)
    async def create_book(payload: LoreBookCreate, user: str = Depends(actor)):
        return private(await run(lorebooks.create_book(
            user, name=payload.name, description=payload.description, entries=_entries(payload.entries),
            source_character_id=payload.source_character_id,
        )))

    @app.post(prefix + "/import/world-info", operation_id="import_character_lorebook_world_info",
              response_model=LoreBook)
    async def import_world_info(payload: WorldInfoImport, user: str = Depends(actor)):
        entries = payload.data.get("entries")
        _entries(entries if isinstance(entries, (list, dict)) else None)
        return private(await run(lorebooks.import_world_info(user, payload.data)))

    @app.get(prefix + "/{lorebook_id}", operation_id="get_character_lorebook", response_model=LoreBook)
    async def get_book(lorebook_id: UUID, user: str = Depends(actor)):
        return private(await run(lorebooks.get_book(user, lorebook_id)))

    @app.put(prefix + "/{lorebook_id}", operation_id="update_character_lorebook", response_model=LoreBook)
    async def update_book(lorebook_id: UUID, payload: LoreBookUpdate, user: str = Depends(actor)):
        fields: dict[str, Any] = {}
        for key in ("name", "description", "entries"):
            if getattr(payload, key) is not None:
                fields[key] = _entries(payload.entries) if key == "entries" else getattr(payload, key)
        if "source_character_id" in payload.model_fields_set:
            fields["source_character_id"] = payload.source_character_id
        return private(await run(lorebooks.update_book(user, lorebook_id, **fields)))

    @app.delete(prefix + "/{lorebook_id}", operation_id="delete_character_lorebook", response_model=LoreBookDeleted)
    async def delete_book(lorebook_id: UUID, user: str = Depends(actor)):
        await run(lorebooks.delete_book(user, lorebook_id))
        return private({"ok": True})

    @app.get(prefix + "/{lorebook_id}/export/world-info", operation_id="export_character_lorebook_world_info")
    async def export_world_info(lorebook_id: UUID, user: str = Depends(actor)):
        name, payload = await run(lorebooks.export_world_info(user, lorebook_id))
        # JSON.stringify(payload, null, 2) as in the original download.
        return Response(json.dumps(payload, ensure_ascii=False, indent=2), media_type="application/json; charset=utf-8", headers={
            "Content-Disposition": _filename(name), "Cache-Control": "private, no-store",
        })

    session = "/api/conversations/{session_id}/lorebooks"

    @app.get(session, operation_id="get_conversation_lorebooks", response_model=SessionLoreBooks)
    async def conversation_books(session_id: UUID, user: str = Depends(actor)):
        return private(await run(lorebooks.session_books(user, session_id)))

    @app.put(session, operation_id="set_conversation_lorebooks", response_model=SessionLoreBooks)
    async def set_conversation_books(session_id: UUID, payload: SessionLoreBooks, user: str = Depends(actor)):
        return private(await run(lorebooks.set_session_books(user, session_id, payload.lorebook_ids)))
