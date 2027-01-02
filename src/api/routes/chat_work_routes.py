"""Chats about work, the owner's asks, what was made, today and the diary (personal edition). See engineering/chat.md."""
from __future__ import annotations

from typing import Any
import uuid

from starlette.exceptions import HTTPException
from starlette.requests import Request

from src.api.operations import Application, Depends, Query
from src.security.field_crypto import FieldCryptoError

from ...services.chats import asks, day, folders, graph, made, owner, people, shape, timeline, today
from ..router_helpers import cookie_auth_dependency
from ..schemas import chats as shapes
from .chat_window_routes import register_windows


def register_chat_work_routes(app: Application, server: Any) -> None:
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    async def owner_of(request: Request) -> uuid.UUID:
        user = await server._get_user_info_from_request(request) or {}
        try:
            return uuid.UUID(str(user.get("id") or user.get("user_id") or ""))
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="個人のアカウントでログインしてください") from exc

    async def act(call: Any) -> Any:
        """LookupError: it is not there, or not this owner's. ValueError: it cannot be done now, and why."""
        try:
            return await call
        except FieldCryptoError as exc:
            raise HTTPException(status_code=409, detail="この会話は開けません") from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=shape.problem(str(exc)) or "見つかりません") from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=409, detail=shape.problem(str(exc)) or "操作できませんでした") from exc

    register_windows(app, server, require_auth, owner_of, act)

    async def workspace_owner(request):
        if not await server._is_admin_user(request):
            raise HTTPException(403, 'Admin only')
        return await owner_of(request)

    @app.get('/api/resources/workspaces', response_model=shapes.WorkspaceOverview)
    async def workspace_overview(request: Request, _: None = Depends(require_auth)):
        from ...services.shared_resources.workspaces import overview
        principal = await workspace_owner(request)
        return await overview(server.get_shared_resource_runtime(), principal)

    @app.post('/api/resources/workspaces')
    async def workspace_manage(payload: shapes.WorkspaceCommand, request: Request, _: None = Depends(require_auth)):
        from ...services.shared_resources.workspaces import WorkspaceReference, WorkspaceError, manage
        ref = WorkspaceReference(await workspace_owner(request), payload.card)
        try:
            return await manage(server.get_shared_resource_runtime(), ref, **payload.model_dump(exclude={'card', 'confirm'}))
        except WorkspaceError as exc:
            raise HTTPException(409, str(exc)) from None
        except (ValueError, RuntimeError, KeyError):
            raise HTTPException(409, '作業場を利用できません') from None

    @app.get("/api/aoidots/today", response_model=shapes.Today)
    async def get_today(request: Request, _: None = Depends(require_auth)):
        return await act(today.show(server, await owner_of(request)))

    @app.get("/api/aoidots/timeline", response_model=shapes.Timeline)
    async def get_timeline(request: Request, hours: int = Query(default=6, ge=1, le=168), _: None = Depends(require_auth)):
        """Who worked on what and when, over all chats."""
        return await act(timeline.overview(server, await owner_of(request), hours))

    @app.get("/api/aoidots/log", response_model=shapes.WorkLog)
    async def get_log(request: Request, chat_id: uuid.UUID | None = None, limit: int = Query(default=200, ge=1, le=2000),
                      _: None = Depends(require_auth)):
        """What everybody did, newest first. ``chat_id`` keeps one chat."""
        return await act(timeline.log(server, await owner_of(request), chat_id=chat_id, limit=limit))

    @app.get("/api/aoidots/chats", response_model=shapes.ChatList)
    async def list_chats(request: Request, status: str | None = Query(default=None, max_length=80), q: str = Query(default="", max_length=200),
                         project_id: uuid.UUID | None = None, task_id: uuid.UUID | None = None, before: str | None = None,
                         limit: int = Query(default=60, ge=1, le=300), _: None = Depends(require_auth)):
        """Without ``before``: everything open and the newest finished ones. ``status`` names several with commas."""
        return await act(owner.rows(server, await owner_of(request), status=status, words=q, project_id=project_id, task_id=task_id,
                                   before=before, limit=limit))

    @app.post("/api/aoidots/chats", response_model=shapes.ChatDetail, status_code=201)
    async def start_chat(payload: shapes.ChatStart, request: Request, _: None = Depends(require_auth)):
        """The same ``client_message_id`` returns the same chat."""
        return await act(owner.start(server, await owner_of(request), payload))

    @app.get("/api/aoidots/chats/choices", response_model=shapes.ChatChoices)
    async def chat_choices(request: Request, _: None = Depends(require_auth)):
        await owner_of(request)
        return await act(people.choices(server))

    @app.get("/api/aoidots/chats/folders", response_model=shapes.ChatFolders)
    async def chat_folders(request: Request, _: None = Depends(require_auth)):
        return await act(folders.choices(server, await owner_of(request)))

    @app.post("/api/aoidots/chats/folders", response_model=shapes.ChatFolder)
    async def check_chat_folder(payload: shapes.ChatFolder, request: Request, _: None = Depends(require_auth)):
        return await act(folders.validate(server, await owner_of(request), payload.folder))

    @app.get("/api/aoidots/chats/{chat_id}", response_model=shapes.ChatDetail)
    async def get_chat(chat_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """Takes the id of the work, or of an older card that became part of the chat, as well."""
        return await act(owner.detail(server, await owner_of(request), chat_id))

    @app.patch("/api/aoidots/chats/{chat_id}", response_model=shapes.ChatDetail)
    async def patch_chat(chat_id: uuid.UUID, payload: shapes.ChatPatch, request: Request, _: None = Depends(require_auth)):
        return await act(owner.change(server, await owner_of(request), chat_id, payload))

    @app.get("/api/aoidots/chats/{chat_id}/messages", response_model=shapes.ChatMessages)
    async def chat_messages(chat_id: uuid.UUID, request: Request, before: uuid.UUID | None = None, after: uuid.UUID | None = None,
                            around: uuid.UUID | None = None, limit: int = Query(default=60, ge=1, le=300), _: None = Depends(require_auth)):
        """Oldest first. ``before``, ``after`` and ``around`` are messages; without them the newest come."""
        return await act(owner.messages(server, await owner_of(request), chat_id, before=before, after=after, around=around, limit=limit))

    @app.post("/api/aoidots/chats/{chat_id}/messages", response_model=shapes.ChatMessage, status_code=201)
    async def say(chat_id: uuid.UUID, payload: shapes.ChatSay, request: Request, _: None = Depends(require_auth)):
        """The same ``client_message_id`` returns the same message. A finished chat goes on."""
        return await act(owner.say(server, await owner_of(request), chat_id, payload))

    @app.delete("/api/aoidots/chats/{chat_id}/messages/{message_id}", response_model=shapes.Gone)
    async def withdraw(chat_id: uuid.UUID, message_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """409 once somebody has read it."""
        await act(owner.withdraw(server, await owner_of(request), chat_id, message_id))
        return shapes.Gone()

    @app.post("/api/aoidots/chats/{chat_id}/stop", response_model=shapes.ChatDetail)
    async def stop_chat(chat_id: uuid.UUID, request: Request, operation_id: uuid.UUID | None = None, _: None = Depends(require_auth)):
        """Everybody stops and nobody starts by themselves. The next words of the owner go on from there."""
        return await act(owner.stop(server, await owner_of(request), chat_id, operation=operation_id))

    @app.post("/api/aoidots/chats/{chat_id}/again", response_model=shapes.ChatDetail)
    async def again(chat_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """Go on with one that stopped or failed, without new words."""
        return await act(owner.again(server, await owner_of(request), chat_id))

    @app.post("/api/aoidots/chats/{chat_id}/members", response_model=shapes.ChatMember, status_code=201)
    async def add_member(chat_id: uuid.UUID, payload: shapes.MemberIn, request: Request, _: None = Depends(require_auth)):
        return await act(people.invite(server, await owner_of(request), chat_id, payload))

    @app.patch("/api/aoidots/chats/{chat_id}/members/{member_id}", response_model=shapes.ChatMember)
    async def patch_member(chat_id: uuid.UUID, member_id: uuid.UUID, payload: shapes.MemberPatch, request: Request,
                           _: None = Depends(require_auth)):
        return await act(people.change(server, await owner_of(request), chat_id, member_id, payload))

    @app.get("/api/aoidots/chats/{chat_id}/graph", response_model=shapes.ChatGraph)
    async def chat_graph(chat_id: uuid.UUID, request: Request, member_id: uuid.UUID | None = None,
                         overview: bool = False, _: None = Depends(require_auth)):
        return await act(graph.show(server, await owner_of(request), chat_id, member_id, overview=overview))

    @app.post("/api/aoidots/chats/{chat_id}/graph", response_model=dict[str, Any])
    async def change_chat_graph(chat_id: uuid.UUID, payload: shapes.GraphAction, request: Request,
                                _: None = Depends(require_auth)):
        return await act(graph.change(server, await owner_of(request), chat_id, payload))

    @app.get("/api/aoidots/chats/{chat_id}/did", response_model=shapes.DidList)
    async def did(chat_id: uuid.UUID, request: Request, member_id: uuid.UUID | None = None, run_id: uuid.UUID | None = None,
                  before: str | None = None, limit: int = Query(default=20, ge=1, le=100), _: None = Depends(require_auth)):
        """What the members did with tools, newest turn first."""
        return await act(people.did(server, await owner_of(request), chat_id, member_id=member_id, run_id=run_id, before=before, limit=limit))

    @app.post("/api/aoidots/chats/{chat_id}/decisions", response_model=shapes.ChatDecision, status_code=201)
    async def decide(chat_id: uuid.UUID, payload: shapes.DecisionIn, request: Request, _: None = Depends(require_auth)):
        return await act(owner.decide(server, await owner_of(request), chat_id, payload))

    @app.delete("/api/aoidots/chats/{chat_id}/decisions/{decision_id}", response_model=shapes.Gone)
    async def undecide(chat_id: uuid.UUID, decision_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        await act(owner.undecide(server, await owner_of(request), chat_id, decision_id))
        return shapes.Gone()

    @app.get("/api/aoidots/asks", response_model=list[shapes.Ask])
    async def list_asks(request: Request, _: None = Depends(require_auth)):
        """Everything that waits for the owner."""
        return await act(asks.waiting(server, await owner_of(request)))

    @app.get("/api/aoidots/asks/{ask_id}", response_model=shapes.Ask)
    async def get_ask(ask_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        return await act(asks.show(server, await owner_of(request), ask_id))

    @app.post("/api/aoidots/asks/{ask_id}/answer", response_model=shapes.Ask)
    async def answer(ask_id: uuid.UUID, payload: shapes.AskAnswer, request: Request, _: None = Depends(require_auth)):
        """The first answer counts. 409 with the present state's reason for a later one or an older version."""
        return await act(asks.answer(server, await owner_of(request), ask_id, payload))

    @app.post("/api/aoidots/asks/{ask_id}/reopen", response_model=shapes.Ask)
    async def reopen(ask_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """Take an answer back while nobody has read it."""
        return await act(asks.reopen(server, await owner_of(request), ask_id))

    @app.get("/api/aoidots/made", response_model=shapes.MadeList)
    async def list_made(request: Request, chat_id: uuid.UUID | None = None, kind: str | None = Query(default=None, max_length=80),
                        q: str = Query(default="", max_length=200), before: str | None = None,
                        limit: int = Query(default=60, ge=1, le=200), _: None = Depends(require_auth)):
        return await act(made.listed(server, await owner_of(request), chat_id=chat_id, kind=kind, words=q, before=before, limit=limit))

    @app.get("/api/aoidots/made/{made_id}", response_model=shapes.MadeList)
    async def get_made(made_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """All versions of the thing, newest first."""
        return await act(made.versions(server, await owner_of(request), made_id))

    @app.get("/api/aoidots/made/{made_id}/diff", response_model=shapes.Diff)
    async def get_diff(made_id: uuid.UUID, request: Request, path: str | None = Query(default=None, max_length=1000),
                       since: int | None = Query(default=None, ge=1), context: int = Query(default=3, ge=0, le=100),
                       _: None = Depends(require_auth)):
        """The whole change up to this version, or only what came after version ``since``."""
        return await act(made.diff(server, await owner_of(request), made_id, path=path, since=since, context=context))

    @app.get("/api/aoidots/made/{made_id}/content")
    async def get_content(made_id: uuid.UUID, request: Request, path: str | None = Query(default=None, max_length=1000),
                          side: str = Query(default="new", pattern="^(old|new)$"), _: None = Depends(require_auth)):
        """The bytes of a picture, a page or a file of that version."""
        return await act(made.content(server, await owner_of(request), made_id, path=path, side=side))

    @app.post("/api/aoidots/made/{made_id}/seen", response_model=shapes.Gone)
    async def seen(made_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        await act(made.seen(server, await owner_of(request), made_id))
        return shapes.Gone()

    @app.post("/api/aoidots/made/{made_id}/undo", response_model=shapes.Made)
    async def undo(made_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """Take what was brought in out again, on the same way it came."""
        return await act(made.undo(server, await owner_of(request), made_id))

    @app.post("/api/aoidots/made/{made_id}/redo", response_model=shapes.Made)
    async def redo(made_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """Stop an undo that has not landed yet, or bring the change in again."""
        return await act(made.redo(server, await owner_of(request), made_id))

    @app.get("/api/aoidots/diary", response_model=shapes.DiaryList)
    async def diary(request: Request, before: str | None = None, limit: int = Query(default=50, ge=1, le=200),
                    _: None = Depends(require_auth)):
        return await act(day.diary(server, await owner_of(request), before=before, limit=limit))

    @app.get("/api/aoidots/diary/{entry_id}", response_model=shapes.DiaryEntry)
    async def diary_entry(entry_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        return await act(day.entry(server, await owner_of(request), entry_id))

    @app.post("/api/aoidots/diary/{entry_id}/undo", response_model=shapes.DiaryEntry)
    async def undo_entry(entry_id: uuid.UUID, request: Request, _: None = Depends(require_auth)):
        """What somebody changed since stays, and is said so."""
        return await act(day.undo(server, await owner_of(request), entry_id))
