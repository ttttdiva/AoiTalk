"""会話のロールプレイ設定（rp-settings）と場面の状態（outfit-state）の API。"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from pydantic import BaseModel
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from src.api.operations import Depends

logger = logging.getLogger("src.api.conversation_routes")


class UpdateRpSettingsRequest(BaseModel):
    """Request model for updating RP steering settings"""

    creativity: Optional[float] = None
    detail: Optional[float] = None
    tempo: Optional[float] = None
    emotion: Optional[float] = None


class UpdateSceneStateRequest(BaseModel):
    """Request model for manually updating per-session character scene state"""

    outfit_stage: Optional[str] = None
    outfit_description: Optional[str] = None
    condition_tags: Optional[list[str]] = None
    location: Optional[str] = None
    pose: Optional[str] = None
    expression: Optional[str] = None


def register(router: Any, context: Any) -> None:
    # ─── RP Steering Settings Endpoints ─────────────────────────────────

    @router.get("/{session_id}/rp-settings")
    async def get_rp_settings(
        session_id: str,
        _: None = Depends(context.require_auth),
        request: Request = None,
    ):
        """Get RP steering slider settings for a session"""
        if not context.repository_available:
            raise HTTPException(status_code=503, detail="Database not available")

        try:
            user_info = context.get_current_user(request)
            if hasattr(user_info, "__await__"):
                user_info = await user_info
            user_id = "default_user"

            repo = context.repository()
            session = await repo.get_session_by_id(session_id)

            if not session:
                raise HTTPException(status_code=404, detail="Session not found")
            visible_user_ids = await context.get_visible_conversation_user_ids(request)
            if not context.session_is_visible(session, visible_user_ids):
                raise HTTPException(status_code=403, detail="Access denied")
            user_info = await context.get_current_conversation_user(request)
            await context.require_session_project_permission(session, user_info)

            rp_settings = session.rp_settings or {
                "creativity": 0.5,
                "detail": 0.5,
                "tempo": 0.5,
                "emotion": 0.5,
            }

            return JSONResponse({"success": True, "rp_settings": rp_settings})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to get RP settings: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.put("/{session_id}/rp-settings")
    async def update_rp_settings(
        session_id: str,
        payload: UpdateRpSettingsRequest,
        _: None = Depends(context.require_auth),
        request: Request = None,
    ):
        """Update RP steering slider settings for a session"""
        if not context.repository_available:
            raise HTTPException(status_code=503, detail="Database not available")

        try:
            user_info = context.get_current_user(request)
            if hasattr(user_info, "__await__"):
                user_info = await user_info
            user_id = "default_user"

            repo = context.repository()
            session = await repo.get_session_by_id(session_id)

            if not session:
                raise HTTPException(status_code=404, detail="Session not found")
            visible_user_ids = await context.get_visible_conversation_user_ids(request)
            if not context.session_is_visible(session, visible_user_ids):
                raise HTTPException(status_code=403, detail="Access denied")
            if not context.session_can_manage(session, user_info):
                raise HTTPException(status_code=403, detail="RP settings management denied")
            await context.require_project_permission(
                session.project_id,
                user_info,
                permission="write",
            )

            # 既存設定にマージ
            current_settings = session.rp_settings or {
                "creativity": 0.5,
                "detail": 0.5,
                "tempo": 0.5,
                "emotion": 0.5,
            }
            updates = {k: v for k, v in payload.model_dump().items() if v is not None}
            # 値のバリデーション (0.0 ~ 1.0)
            for key, val in updates.items():
                if not (0.0 <= val <= 1.0):
                    raise HTTPException(
                        status_code=400,
                        detail=f"{key} は 0.0 ~ 1.0 の範囲で指定してください",
                    )
            current_settings.update(updates)

            # DB更新
            from sqlalchemy import update as sa_update
            from ...memory.models import ConversationSession as SessionModel
            from ...memory.database import get_database_manager
            import uuid as uuid_mod

            db_manager = get_database_manager()
            db_session = await db_manager.get_session()
            try:
                stmt = (
                    sa_update(SessionModel)
                    .where(SessionModel.id == uuid_mod.UUID(session_id))
                    .values(rp_settings=current_settings)
                )
                await db_session.execute(stmt)
                await db_session.commit()
            finally:
                await db_session.close()

            return JSONResponse({"success": True, "rp_settings": current_settings})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to update RP settings: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    # ─── Scene State Continuity Endpoints ────────────────────────────────

    @router.get("/{session_id}/outfit-state")
    async def get_scene_state(
        session_id: str,
        _: None = Depends(context.require_auth),
        request: Request = None,
    ):
        """Get current character scene state (outfit/condition/location/pose) for a session"""
        if not context.repository_available:
            raise HTTPException(status_code=503, detail="Database not available")

        try:
            from ...services.scene_state_service import (
                is_default_scene_state,
                normalize_scene_state,
            )

            repo = context.repository()
            session = await repo.get_session_by_id(session_id)
            if not session:
                raise HTTPException(status_code=404, detail="Session not found")
            visible_user_ids = await context.get_visible_conversation_user_ids(request)
            if not context.session_is_visible(session, visible_user_ids):
                raise HTTPException(status_code=403, detail="Access denied")
            user_info = await context.get_current_conversation_user(request)
            await context.require_session_project_permission(session, user_info)

            ctx = session.context if isinstance(session.context, Mapping) else {}
            state = normalize_scene_state(ctx.get("scene_state"))
            return JSONResponse(
                {
                    "success": True,
                    "scene_state": state,
                    "is_default": is_default_scene_state(state),
                }
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to get scene state: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.put("/{session_id}/outfit-state")
    async def update_scene_state(
        session_id: str,
        payload: UpdateSceneStateRequest,
        _: None = Depends(context.require_auth),
        request: Request = None,
    ):
        """Manually update character scene state for a session"""
        if not context.repository_available:
            raise HTTPException(status_code=503, detail="Database not available")

        try:
            from ...services.scene_state_service import (
                OUTFIT_STAGES,
                is_default_scene_state,
                normalize_scene_state,
                save_session_scene_state,
            )

            user_info = await context.get_current_conversation_user(request)
            repo = context.repository()
            session = await repo.get_session_by_id(session_id)
            if not session:
                raise HTTPException(status_code=404, detail="Session not found")
            visible_user_ids = await context.get_visible_conversation_user_ids(request)
            if not context.session_is_visible(session, visible_user_ids):
                raise HTTPException(status_code=403, detail="Access denied")
            if not context.session_can_manage(session, user_info):
                raise HTTPException(status_code=403, detail="Scene state management denied")
            await context.require_project_permission(
                session.project_id,
                user_info,
                permission="write",
            )

            ctx = session.context if isinstance(session.context, Mapping) else {}
            current = normalize_scene_state(ctx.get("scene_state"))
            updates = payload.model_dump(exclude_unset=True)
            if "outfit_stage" in updates and updates["outfit_stage"] is not None:
                stage_val = str(updates["outfit_stage"]).strip().casefold()
                if stage_val not in OUTFIT_STAGES:
                    raise HTTPException(
                        status_code=400,
                        detail=f"outfit_stage は {', '.join(OUTFIT_STAGES)} のいずれかを指定してください",
                    )
                current["outfit_stage"] = stage_val
            if "outfit_description" in updates and updates["outfit_description"] is not None:
                current["outfit_description"] = str(updates["outfit_description"]).strip()
            if "condition_tags" in updates and updates["condition_tags"] is not None:
                current["condition_tags"] = updates["condition_tags"]
            if "location" in updates and updates["location"] is not None:
                current["location"] = str(updates["location"]).strip()
            if "pose" in updates and updates["pose"] is not None:
                current["pose"] = str(updates["pose"]).strip()
            if "expression" in updates and updates["expression"] is not None:
                current["expression"] = str(updates["expression"]).strip()

            current["updated_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            saved = await save_session_scene_state(session_id, current)
            return JSONResponse(
                {
                    "success": True,
                    "scene_state": saved,
                    "is_default": is_default_scene_state(saved),
                }
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to update scene state: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.delete("/{session_id}/outfit-state")
    async def delete_scene_state(
        session_id: str,
        _: None = Depends(context.require_auth),
        request: Request = None,
    ):
        """Reset character scene state for a session to default"""
        if not context.repository_available:
            raise HTTPException(status_code=503, detail="Database not available")

        try:
            from ...services.scene_state_service import reset_session_scene_state

            user_info = await context.get_current_conversation_user(request)
            repo = context.repository()
            session = await repo.get_session_by_id(session_id)
            if not session:
                raise HTTPException(status_code=404, detail="Session not found")
            visible_user_ids = await context.get_visible_conversation_user_ids(request)
            if not context.session_is_visible(session, visible_user_ids):
                raise HTTPException(status_code=403, detail="Access denied")
            if not context.session_can_manage(session, user_info):
                raise HTTPException(status_code=403, detail="Scene state management denied")
            await context.require_project_permission(
                session.project_id,
                user_info,
                permission="write",
            )

            fresh = await reset_session_scene_state(session_id)
            return JSONResponse(
                {
                    "success": True,
                    "scene_state": fresh,
                    "is_default": True,
                }
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to reset scene state: {e}")
            raise HTTPException(status_code=500, detail=str(e))
