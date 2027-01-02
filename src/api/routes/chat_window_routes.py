"""Authenticated participation from a CLI opened by the owner."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.requests import Request

from src.api.operations import Application, Depends
from src.api.schemas import chats as shapes
from src.services.chats import window


class WindowAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID


class WindowJoin(WindowAction):
    name: str = Field(min_length=1, max_length=64)


class WindowDecision(WindowAction):
    text: str = Field(min_length=1, max_length=4000)
    refs: list[shapes.Ref] = Field(default_factory=list, max_length=shapes.MAX_REFS)

    @field_validator("text")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("本文を入力してください")
        return value


class WindowSay(WindowDecision):
    text: str = Field(min_length=1, max_length=shapes.MAX_WORDS)
    to: list[str] = Field(default_factory=list, max_length=20)
    reply_to: UUID | None = None


class WindowWait(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt: UUID | None = None
    seconds: int = Field(default=20, ge=0, le=30)


class WindowMember(BaseModel):
    window_id: UUID
    member_id: UUID
    handle: str
    message_id: UUID | None = None


class WindowBatch(BaseModel):
    messages: list[shapes.ChatMessage]
    receipt: UUID | None = None
    more: bool


def register_windows(app: Application, server: Any, auth: Any, owner_of: Any, act: Any) -> None:
    path = "/api/aoidots/chats/{chat_id}/windows/{window_id}"

    @app.post(path + "/join", response_model=WindowMember)
    async def join_window(chat_id: UUID, window_id: UUID, payload: WindowJoin, request: Request, _: None = Depends(auth)):
        return await act(window.change(server, await owner_of(request), chat_id, window_id, payload.operation_id, name=payload.name))

    @app.post(path + "/leave", response_model=WindowMember)
    async def leave_window(chat_id: UUID, window_id: UUID, payload: WindowAction, request: Request, _: None = Depends(auth)):
        return await act(window.change(server, await owner_of(request), chat_id, window_id, payload.operation_id))

    @app.post(path + "/say", response_model=WindowMember)
    async def say_from_window(chat_id: UUID, window_id: UUID, payload: WindowSay, request: Request, _: None = Depends(auth)):
        wish = shapes.ChatSay(client_message_id=str(payload.operation_id), text=payload.text, refs=payload.refs,
                              to=payload.to, reply_to=str(payload.reply_to) if payload.reply_to else None)
        return await act(window.change(server, await owner_of(request), chat_id, window_id, payload.operation_id, say=wish))

    @app.post(path + "/decide", response_model=WindowMember)
    async def decide_from_window(chat_id: UUID, window_id: UUID, payload: WindowDecision, request: Request, _: None = Depends(auth)):
        wish = shapes.DecisionIn(text=payload.text, refs=payload.refs)
        return await act(window.change(server, await owner_of(request), chat_id, window_id, payload.operation_id, decide=wish))

    @app.post(path + "/wait", response_model=WindowBatch)
    async def wait_in_window(chat_id: UUID, window_id: UUID, payload: WindowWait, request: Request, _: None = Depends(auth)):
        return await act(window.wait(server, await owner_of(request), chat_id, window_id, payload.receipt, payload.seconds))
