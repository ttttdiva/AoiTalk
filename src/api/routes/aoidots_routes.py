"""The AoiDots desk: its conversations, its model and its control settings."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from src.api.operations import Depends, Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src import special_routes

from ...aoidots import context_policy, control_plane, state as aoidots_state
from ...app_config_store import update_app_config_keys_sync
from ...features import Features
from ...llm.openai_compatible_local_profiles import strata_model_profile, strata_model_profiles
from ...aoidots.desk import AoiDotsDesk, RequiredContextTooLarge, DESK_MODEL_SETTING
# edition:personal begin personal-ai
from ...services import dola_basic_chat
# edition:personal end personal-ai
from ...services import aoidots_files
from ...services.chat_attachment_limits import MAX_CHAT_ATTACHMENTS
from ...memory.conversation_repository import (
    ConversationMessageAuthorizationRejected,
    ConversationMessageIdempotencyConflict,
)
from ..router_helpers import cookie_auth_dependency
from .client_resources import MessageReactions

if TYPE_CHECKING:
    from ..schemas.chats import Ref

logger = logging.getLogger(__name__)


#: A longer text comes as a file.
MAX_WORDS = 100_000


class AoidotsChatLink(BaseModel):
    """Chat state comes from chat.changed."""

    type: Literal["chat"]
    id: str
    title: str


class AoidotsCardOut(BaseModel):
    type: Literal["task", "doc", "work_rule"]
    id: str
    title: str = ""
    status: str | None = None
    project_id: str | None = None
    work_rule: dict | None = None


class AoidotsAttachment(BaseModel):
    """A file saved through /api/user/attachments."""

    name: str = Field(max_length=512)
    path: str = Field(max_length=2048)
    size: int | None = None
    mime_type: str | None = None


class AoidotsMessageOut(BaseModel):
    id: str
    metadata: MessageReactions | None = None
    role: Literal["user", "assistant"]
    content: str
    kind: str = "message"
    cards: list[AoidotsChatLink | AoidotsCardOut] | None = None
    refs: list[Ref] | None = None
    attachments: list[AoidotsAttachment] | None = None
    model: str | None = None
    client_message_id: str | None = None
    created_at: str | None = None
    reply_to_client_message_id: str | None = None
    reply_to_client_message_ids: list[str] | None = None


class AoidotsThreadOut(BaseModel):
    session_id: str
    messages: list[AoidotsMessageOut]
    # What the reply under way is doing now.
    doing: str | None = None
    started_at: str | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list)
    phase: str | None = None


class AoidotsPostIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(max_length=MAX_WORDS)
    client_message_id: str = Field(min_length=1, max_length=512)
    session_id: UUID | None = None
    refs: list[Ref] = Field(default_factory=list, max_length=20)
    attachments: list[AoidotsAttachment] = Field(default_factory=list, max_length=MAX_CHAT_ATTACHMENTS)


class AoidotsPostOut(BaseModel):
    accepted: bool = True
    user_message: AoidotsMessageOut
    reply_message: AoidotsMessageOut | None = None
    session_id: str | None = None


# edition:personal begin personal-ai
class AoidotsDolaBasicRouteOut(BaseModel):
    id: Literal["dola-basic-chat"] = "dola-basic-chat"
    candidate: bool
    setting_enabled: bool | None = None
# edition:personal end personal-ai


class AoidotsResetOut(BaseModel):
    session_id: str


class AoidotsStopIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID | None = None


class AoidotsStopOut(BaseModel):
    session_id: str
    stopped: bool


class AoidotsDeskModelOut(BaseModel):
    id: str
    label: str
    disabled_by: Literal["provider", "model"] | None = None


class AoidotsDeskModelsOut(BaseModel):
    session_id: str
    # null is 自動: the desk's own ranking.
    selected: str | None = None
    models: list[AoidotsDeskModelOut]


class AoidotsDeskModelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    model: str | None = Field(default=None, max_length=256)


class AoidotsControlPlanePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: control_plane.ControlMode = "cloud"
    model_id: str | None = None
    roles: list[control_plane.ControlRole] = Field(default_factory=lambda: list(control_plane.DEFAULT_ROLES))
    concurrency: Literal[1] = 1
    keep_warm: bool = True
    cloud_fallback: bool = True
    paused_harnesses: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_update(self) -> AoidotsControlPlanePatch:
        if self.model_id is not None:
            profile = strata_model_profile(self.model_id)
            if profile is None:
                raise ValueError("Unknown Strata model")
            self.model_id = profile["id"]
        if len(set(self.roles)) != len(self.roles):
            raise ValueError("Duplicate AoiDots control roles")
        from src.jobs.team_composition import ALL_EXECUTORS
        if len(set(self.paused_harnesses)) != len(self.paused_harnesses) or any(
            value not in ALL_EXECUTORS for value in self.paused_harnesses
        ):
            raise ValueError("Unknown or duplicate AoiDots harness")
        return self


class AoidotsControlModel(BaseModel):
    id: str
    label: str
    disabled_by: Literal["provider", "model"] | None = None


def control_models(config: Any, selected: str | None) -> list[AoidotsControlModel]:
    from ...jobs.model_ledger import route_disabled_by

    names = {profile["id"]: profile["label"] for profile in strata_model_profiles()}
    if selected:
        names.setdefault(selected, selected)
    return [
        AoidotsControlModel(id=model, label=label,
                            disabled_by=route_disabled_by(config, "local_llm", control_plane.PROVIDER, model))
        for model, label in names.items()
    ]


class AoidotsContextSettingsOut(BaseModel):
    settings: context_policy.ContextSettings
    defaults: context_policy.ContextSettings
    can_update: bool


class AoidotsControlPlaneOut(control_plane.ControlSettings):
    model_id: str | None
    configured_model_id: str | None
    can_update: bool
    models: list[AoidotsControlModel]
    runtime: control_plane.ControlRuntime
    pausable_harnesses: list[str] = Field(default_factory=list)


async def _resolve_owner_user_id(server: Any, request: Request) -> str:
    getter = getattr(server, "_get_user_info_from_request", None)
    user_info = await getter(request) if callable(getter) else None
    if isinstance(user_info, dict):
        user_id = str(user_info.get("id") or user_info.get("user_id") or "").strip()
        if user_id:
            return user_id
    if getattr(server, "auth_enabled", True) is False:
        return "default_user"
    raise HTTPException(status_code=401, detail="Authentication required")


def _desk(server: Any) -> AoiDotsDesk:
    desk = getattr(server, "_aoidots_desk", None)
    if desk is None:
        desk = AoiDotsDesk(server)
        try:
            server._aoidots_desk = desk
        except Exception:
            pass
    return desk


# 特別経路の切り替えがある版では、登録した経路が項目を足す。
if TYPE_CHECKING:
    ControlPlanePatch = AoidotsControlPlanePatch
    ControlPlaneOut = AoidotsControlPlaneOut
else:
    ControlPlanePatch = special_routes.current().extend_control_patch(AoidotsControlPlanePatch)
    ControlPlaneOut = special_routes.current().extend_control_out(AoidotsControlPlaneOut)


def register_aoidots_routes(app: Application, server: Any) -> None:
    # The shared Ref schema itself uses AoidotsAttachment.
    from ..schemas.chats import Ref

    for model in (AoidotsPostIn, AoidotsMessageOut, AoidotsPostOut, AoidotsThreadOut):
        model.model_rebuild(_types_namespace={"Ref": Ref})
    special = special_routes.current()
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    control_settings_lock = asyncio.Lock()
    context_settings_lock = asyncio.Lock()

    async def can_update_control(request: Request) -> bool:
        return getattr(server, "auth_enabled", True) is False or bool(await server._is_admin_user(request))

    @app.get("/api/aoidots/context-settings", response_model=AoidotsContextSettingsOut)
    async def get_context_settings(request: Request, _: None = Depends(require_auth)):
        await _resolve_owner_user_id(server, request)
        return AoidotsContextSettingsOut(settings=context_policy.settings(server.config),
                                         defaults=context_policy.ContextSettings(),
                                         can_update=await can_update_control(request))

    @app.patch("/api/aoidots/context-settings", response_model=AoidotsContextSettingsOut)
    async def patch_context_settings(payload: context_policy.ContextSettings, request: Request,
                                     _: None = Depends(require_auth)):
        await _resolve_owner_user_id(server, request)
        if not await can_update_control(request):
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        patch = payload.model_dump(exclude_unset=True)
        if patch:
            async with context_settings_lock:
                key = context_policy.SETTING_KEY
                current = context_policy.settings(server.config)
                updated = context_policy.ContextSettings.model_validate({**current.model_dump(), **patch})
                changes = {f"{key}.{name}": value for name, value in patch.items()}
                if not await asyncio.to_thread(update_app_config_keys_sync, changes):
                    raise HTTPException(status_code=500, detail="AoiDots の設定を保存できませんでした")
                server.config.set(key, updated.model_dump(mode="json"))
        return AoidotsContextSettingsOut(settings=context_policy.settings(server.config),
                                         defaults=context_policy.ContextSettings(), can_update=True)

    async def control_snapshot(can_update: bool) -> ControlPlaneOut:
        from src.jobs.team_composition import ALL_EXECUTORS
        policy = control_plane.settings(server.config)
        model = await asyncio.to_thread(control_plane.selected_model, server.config, policy)
        return ControlPlaneOut(
            **{**policy.model_dump(), "model_id": model, **special.control_values(server.config)},
            configured_model_id=policy.model_id,
            can_update=can_update,
            pausable_harnesses=list(ALL_EXECUTORS),
            models=control_models(server.config, policy.model_id),
            runtime=await control_plane.runtime_status(server.config, model),
        )

    @app.get("/api/aoidots/control-plane", response_model=ControlPlaneOut)
    async def get_control_plane(request: Request, _: None = Depends(require_auth)):
        await _resolve_owner_user_id(server, request)
        return await control_snapshot(await can_update_control(request))

    @app.patch("/api/aoidots/control-plane", response_model=ControlPlaneOut)
    async def patch_control_plane(
        payload: ControlPlanePatch, request: Request, _: None = Depends(require_auth),
    ):
        await _resolve_owner_user_id(server, request)
        if not await can_update_control(request):
            raise HTTPException(status_code=403, detail="Administrator privileges required")
        patch = payload.model_dump(exclude_unset=True)
        if Features.is_enterprise() and special.control_key in patch:
            raise HTTPException(status_code=403, detail="This setting is not available in Enterprise")
        if patch:
            from ...jobs.prepaid_allowance import BILLING_KEY, billing_of
            from ...jobs.routing import clear_route_health

            async with control_settings_lock:
                key = control_plane.SETTING_KEY
                policy = control_plane.settings(server.config)
                updated = control_plane.ControlSettings.model_validate({**policy.model_dump(), **patch})
                if updated.model_id and updated.model_id != policy.model_id:
                    from ...jobs.model_ledger import disabled_message, route_disabled_by
                    from ...llm.manager import TargetConfig

                    target = TargetConfig(server.config, {f"{key}.paused_harnesses": updated.paused_harnesses})
                    if reason := route_disabled_by(target, "local_llm", control_plane.PROVIDER, updated.model_id):
                        raise HTTPException(status_code=403, detail=disabled_message(reason))
                changes = {f"{key}.{name}": value for name, value in patch.items()}
                stored = updated.model_dump(mode="json")
                if "paused_harnesses" in patch:
                    changes[BILLING_KEY] = billing_of(updated.paused_harnesses)
                    # What failed before says nothing about a route that was switched on again.
                    if back := sorted(set(policy.paused_harnesses) - set(updated.paused_harnesses)):
                        changes["agent_jobs.route_health_reset_at"] = clear_route_health(server.config, back)
                if special.control_key:
                    stored[special.control_key] = patch.get(special.control_key, special.enabled(server.config))
                if not await asyncio.to_thread(update_app_config_keys_sync, changes):
                    raise HTTPException(status_code=500, detail="AoiDots の設定を保存できませんでした")
                server.config.set(key, stored)
                for name in changes.keys() & {BILLING_KEY, "agent_jobs.route_health_reset_at"}:
                    server.config.set(name, changes[name])
                if patch.keys() - {special.control_key, "paused_harnesses"} or (
                    "local_llm" in updated.paused_harnesses
                ) != ("local_llm" in policy.paused_harnesses):
                    await control_plane.policy_changed(server.config)
        return await control_snapshot(True)

    @app.get("/api/aoidots/thread", response_model=AoidotsThreadOut)
    async def get_thread(request: Request, session_id: UUID | None = None, _: None = Depends(require_auth)):
        owner = await _resolve_owner_user_id(server, request)
        try:
            thread_id, messages = await aoidots_state.AoiDotsThread.list_messages(
                server, owner, session_id=str(session_id) if session_id else None, separate_reports=True,
                include_reactions=True,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="AoiDots thread not found") from exc
        gen_status = (
            server.get_conversation_generation_status(thread_id)
            if hasattr(server, "get_conversation_generation_status")
            else {}
        )
        return AoidotsThreadOut(
            session_id=thread_id,
            messages=[AoidotsMessageOut(**m) for m in messages],
            doing=_desk(server).doing(thread_id),
            started_at=gen_status.get("started_at"),
            steps=list(gen_status.get("steps") or []),
            phase=gen_status.get("phase"),
        )

    async def desk_models(owner: str, session_id: str) -> AoidotsDeskModelsOut:
        desk = _desk(server)
        try:
            context = await aoidots_state.thread_context(server, owner, session_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="AoiDots thread not found") from exc
        chosen = desk.preferred_model(context)
        models = await desk.desk_models(owner, current=chosen)
        return AoidotsDeskModelsOut(
            session_id=session_id, models=[AoidotsDeskModelOut(**model) for model in models],
            selected=chosen if any(model["id"] == chosen for model in models) else None,
        )

    @app.get("/api/aoidots/desk-model", response_model=AoidotsDeskModelsOut)
    async def get_desk_model(request: Request, session_id: UUID | None = None, _: None = Depends(require_auth)):
        owner = await _resolve_owner_user_id(server, request)
        thread = str(session_id) if session_id else await aoidots_state.get_or_create_thread(server, owner)
        return await desk_models(owner, thread)

    @app.put("/api/aoidots/desk-model", response_model=AoidotsDeskModelsOut)
    async def put_desk_model(payload: AoidotsDeskModelIn, request: Request, _: None = Depends(require_auth)):
        """Choose who writes to the owner in one conversation. Rankings and other conversations do not change."""
        owner = await _resolve_owner_user_id(server, request)
        session_id = str(payload.session_id)
        if payload.model is not None:
            from ...jobs.model_ledger import disabled_message

            models = await _desk(server).desk_models(owner, current=payload.model)
            target = next((model for model in models if model["id"] == payload.model), None)
            if not target:
                raise HTTPException(status_code=409, detail="このモデルはいま会話で使えません。")
            if reason := target.get("disabled_by"):
                raise HTTPException(status_code=403, detail=disabled_message(reason))
        try:
            await aoidots_state.set_thread_setting(server, owner, session_id, DESK_MODEL_SETTING, payload.model)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="AoiDots thread not found") from exc
        return await desk_models(owner, session_id)

    # edition:personal begin personal-ai
    @app.get("/api/aoidots/dola-basic-chat", response_model=AoidotsDolaBasicRouteOut, response_model_exclude_none=True)
    async def dola_basic_route(request: Request, _: None = Depends(require_auth)):
        owner = await _resolve_owner_user_id(server, request)
        return AoidotsDolaBasicRouteOut(candidate=dola_basic_chat.available(server.config, owner),
                                       setting_enabled=dola_basic_chat.saved_enabled(server.config, owner))
    # edition:personal end personal-ai

    # edition:personal begin personal-ai
    @app.post("/api/aoidots/dola-basic-chat", response_model=AoidotsPostOut, status_code=202)
    async def post_dola_basic(payload: AoidotsPostIn, request: Request, _: None = Depends(require_auth)):
        return await schedule_message(payload, request, basic_chat=True)
    # edition:personal end personal-ai

    @app.post("/api/aoidots/messages", response_model=AoidotsPostOut, status_code=202)
    async def post_message(payload: AoidotsPostIn, request: Request, _: None = Depends(require_auth)):
        return await schedule_message(payload, request, basic_chat=False)

    async def schedule_message(payload: AoidotsPostIn, request: Request, *, basic_chat: bool):
        owner = await _resolve_owner_user_id(server, request)
        request_key = payload.client_message_id.strip()
        invalid = (not request_key or request_key.startswith("aoidots:")
                   or not payload.content.strip() and not payload.attachments and not payload.refs
                   or basic_chat and (payload.attachments or payload.refs))
        # edition:personal begin personal-ai
        invalid = (invalid or request_key.startswith(dola_basic_chat.REQUEST_PREFIX) != basic_chat
                   or (basic_chat and len(request_key) <= len(dola_basic_chat.REQUEST_PREFIX)))
        # edition:personal end personal-ai
        if invalid:
            raise HTTPException(status_code=422, detail="Invalid AoiDots message or client_message_id")
        # edition:personal begin personal-ai
        if basic_chat and len(payload.content) > dola_basic_chat.MAX_PROMPT:
            raise HTTPException(status_code=422, detail="Dola Basic Chat message is too long")
        if basic_chat and not dola_basic_chat.available(server.config, owner):
            raise HTTPException(status_code=409, detail="Dola Basic Chat is not available")
        # edition:personal end personal-ai
        target_thread = str(payload.session_id) if payload.session_id else await aoidots_state.request_thread(
            server, owner, request_key,
        )
        try:
            files = await asyncio.to_thread(aoidots_files.checked, server._resolve_workspace_root(), owner,
                                            [item.model_dump() for item in payload.attachments]) if payload.attachments else []
        except LookupError as exc:
            raise HTTPException(status_code=422, detail=f"添付ファイルが見つかりません: {exc}") from exc
        content = aoidots_files.told(payload.content, files)
        named = None
        # edition:personal begin free-team
        if not basic_chat and Features.autonomous_agent_runtime():
            from ...services.chats import desk_tool

            try:
                named = await desk_tool.addressed(server, payload.content)
            except (ValueError, LookupError, RuntimeError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        # edition:personal end free-team
        try:
            user_message, replayed = await aoidots_state.append_message_with_status(
                server,
                owner,
                role="user",
                content=content,
                refs=[ref.model_dump(exclude_none=True) for ref in payload.refs] or None,
                named=named,
                trailing=payload.content[len(payload.content.rstrip()):] if files else "",
                attachments=[{key: value for key, value in item.items() if key != "place"} for item in files] or None,
                client_message_id=request_key,
                target_session_id=target_thread,
            )
        except ConversationMessageIdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail="client_message_id conflict") from exc
        except ConversationMessageAuthorizationRejected as exc:
            raise HTTPException(status_code=409, detail="AoiDots thread was reset") from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="AoiDots thread not found") from exc
        session_id = user_message.get("_session_id")
        if replayed and (user_message.get("refs") or []) != [r.model_dump(exclude_none=True) for r in payload.refs]:
            raise HTTPException(status_code=409, detail="同じ送信IDで参照先が変わっています。")
        reply = None
        # edition:personal begin free-team
        if not basic_chat and user_message.get("_named") and Features.autonomous_agent_runtime():
            try:
                reply = await desk_tool.direct(server, owner, user_message)
            except (ValueError, LookupError, RuntimeError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        # edition:personal end free-team
        if not replayed and reply is None:
            desk = _desk(server)
            if not basic_chat:
                if not desk.steer_active_turn(
                    session_id,
                    content,
                    client_message_id=request_key,
                    user_message_id=user_message["id"],
                    files=files,
                ):
                    desk.start_turn(
                        owner,
                        content,
                        client_message_id=request_key,
                        session_id=session_id,
                        user_message_id=user_message["id"],
                        files=files,
                    )
            # edition:personal begin personal-ai
            else:
                async def _run_basic_reply() -> None:
                    try:
                        text = await dola_basic_chat.reply(server.config, owner=owner, session_id=session_id,
                                                           text=payload.content)
                        await aoidots_state.post_assistant_message(
                            server, owner, text, kind="dola_basic_chat",
                            client_message_id=aoidots_state.response_message_key("reply", request_key),
                            target_session_id=session_id, reply_to_client_message_id=request_key,
                        )
                    except Exception as exc:
                        logger.warning("aoidots background reply failed: %s", type(exc).__name__, exc_info=True)
                        notice = "Dolaの無料チャットから返答を確認できませんでした。別モデルへの送信はしていません。"
                        try:
                            await aoidots_state.post_assistant_message(
                                server,
                                owner,
                                notice,
                                kind="message",
                                client_message_id=aoidots_state.response_message_key("reply", request_key),
                                target_session_id=session_id,
                                reply_to_client_message_id=request_key,
                            )
                        except Exception:
                            logger.debug("aoidots fallback error message failed", exc_info=True)

                desk.track_task(asyncio.get_running_loop().create_task(_run_basic_reply()))
            # edition:personal end personal-ai

        return JSONResponse(
            status_code=202,
            content=AoidotsPostOut(
                accepted=True,
                user_message=AoidotsMessageOut(**user_message),
                reply_message=AoidotsMessageOut(**reply) if reply else None,
                session_id=session_id,
            ).model_dump(mode="json"),
        )

    @app.post("/api/aoidots/stop", response_model=AoidotsStopOut)
    async def stop_reply(payload: AoidotsStopIn, request: Request, _: None = Depends(require_auth)):
        owner = await _resolve_owner_user_id(server, request)
        session_id = str(payload.session_id) if payload.session_id else await aoidots_state.get_or_create_thread(server, owner)
        try:
            await aoidots_state.thread_context(server, owner, session_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="AoiDots thread not found") from exc
        stopped = await _desk(server).stop_turn(owner, session_id)
        return AoidotsStopOut(session_id=session_id, stopped=stopped)

    @app.post("/api/aoidots/reset", response_model=AoidotsResetOut)
    async def reset_thread(request: Request, _: None = Depends(require_auth)):
        owner = await _resolve_owner_user_id(server, request)
        session_id = await aoidots_state.AoiDotsThread.create_thread(server, owner)
        return AoidotsResetOut(session_id=session_id)
