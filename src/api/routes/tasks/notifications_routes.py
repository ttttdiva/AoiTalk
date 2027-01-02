"""通知・ユーザー設定・通知設定のエンドポイント。"""

from __future__ import annotations

import asyncio
import os

import jwt
from src.api.operations import Operations, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request

from ....memory.user_repository import UserRepository
from ....persona_slot import current as persona
from ....services.clip_ingest_policy import sanitize_clip_ingest_settings
from ....services.masking_policy import masking_status, set_user_preference
from ....services.onboarding_guide_state import (
    ONBOARDING_GUIDE_KEY,
    OnboardingGuideValidationError,
    apply_onboarding_guide_patch,
    normalize_onboarding_guide,
    validate_onboarding_guide_patch,
)
from ....services.task_management_service import TaskManagementError
from ._shared import (
    NotificationSettingsPayload,
    TaskRouterContext,
    UserNotificationPreferencesPayload,
    WebPushSubscriptionPayload,
    WebPushSubscriptionDeletePayload,
)
from ...uuid_http import parse_uuid_or_400
from ..conversation_people_routes import APPEARANCE_KEYS, appearance, publish_person_change, validate_appearance_patch


def _check_push_owner(request: Request, user_id: object, *, required: bool = False) -> None:
    """The cookie authenticates the caller. A tab may additionally pin the intended account."""
    values = request.headers.getlist("x-aoitalk-push-owner")
    if (required or values) and values != [str(user_id)]:
        raise HTTPException(409, "認証状態が変わりました。通知設定を開き直してください。")


def register_notification_routes(router: Operations, ctx: TaskRouterContext) -> None:
    require_auth_dependency = ctx.require_auth_dependency
    get_db_manager = ctx.get_db_manager
    service = ctx.service
    _get_current_user = ctx.get_current_user
    _translate_service_error = ctx.translate_service_error

    @router.get("/notifications")
    async def list_notifications(
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        _check_push_owner(request, user_id)
        ids = request.query_params.getlist("notification_id")
        if len(ids) > 1 or (ids and not ids[0].strip()):
            raise HTTPException(400, "Invalid notification_id")
        selected = parse_uuid_or_400(ids[0], "notification_id") if ids else None
        session = await get_db_manager().get_session()
        try:
            return await service.list_notifications(
                session,
                user_id=user_id,
                **({"notification_id": selected} if selected is not None else {}),
                unread_only=request.query_params.get("unread_only", "false").lower()
                in {"1", "true", "yes"},
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.get("/users/me/notification-preferences")
    async def get_user_notification_preferences(
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            return await service.get_user_notification_preferences(
                session, user_id=user_id
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.patch("/users/me/notification-preferences")
    async def update_user_notification_preferences(
        payload: UserNotificationPreferencesPayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            return await service.update_user_notification_preferences(
                session,
                user_id=user_id,
                task_notification_minutes_before=payload.task_notification_minutes_before,
                task_notifications_default_enabled=payload.task_notifications_default_enabled,
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.get("/web-push/vapid-public-key")
    async def get_web_push_vapid_public_key(
        _request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        return await service.get_web_push_vapid_public_key()

    @router.post("/web-push/subscription/current")
    async def check_web_push_subscription(
        payload: WebPushSubscriptionPayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        """A matching installed subscription can be resumed without transferring its ownership."""
        user_id, _ = await _get_current_user(request)
        _check_push_owner(request, user_id, required=True)
        session = await get_db_manager().get_session()
        try:
            return await service.check_web_push_subscription(
                session,
                user_id=user_id,
                endpoint=payload.endpoint,
                p256dh=payload.p256dh,
                auth=payload.auth,
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.post("/web-push/subscription")
    async def upsert_web_push_subscription(
        payload: WebPushSubscriptionPayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        _check_push_owner(request, user_id)
        session = await get_db_manager().get_session()
        try:
            return await service.upsert_web_push_subscription(
                session,
                user_id=user_id,
                endpoint=payload.endpoint,
                p256dh=payload.p256dh,
                auth=payload.auth,
                expiration_time=payload.expiration_time,
                content_encoding=payload.content_encoding,
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.delete("/web-push/subscription")
    async def remove_web_push_subscription(
        payload: WebPushSubscriptionDeletePayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        _check_push_owner(request, user_id)
        session = await get_db_manager().get_session()
        try:
            return await service.remove_web_push_subscription(
                session, user_id=user_id, endpoint=payload.endpoint
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    def _settings_response(settings: dict, user_id: object) -> dict:
        # ``onboarding_guide`` is always reported in normalized form (default
        # when the user has never touched it) so a client can decide whether
        # the first-login guide is still pending.  The stored settings dict is
        # only rewritten when the key already exists.
        guide = normalize_onboarding_guide(settings.get(ONBOARDING_GUIDE_KEY))
        if ONBOARDING_GUIDE_KEY in settings:
            settings = {**settings, ONBOARDING_GUIDE_KEY: guide}
        looks = appearance(settings)
        settings = {**settings, **{key: looks[key] for key in APPEARANCE_KEYS if key in settings}}
        response = {"settings": settings, **looks, ONBOARDING_GUIDE_KEY: guide, "companion_owner": str(user_id)}
        config = getattr(service, "config", None)
        if config is not None:
            # クラウド送信時のマスキング。利用者の設定はアプリ設定側に持つ。
            response["cloud_masking"] = masking_status(config, str(user_id))
        return response

    async def _require_owner_session(request: Request, user_id: object) -> None:
        """ブラウザの本人セッションだけに許す変更。サービス用の認証では通さない。"""

        cookie_scope = dict(request.scope)
        cookie_scope["headers"] = [
            (name, value) for name, value in request.scope["headers"]
            if name.lower() == b"cookie"
        ]
        # A Next.js password-reset JWT shares the signing key but is not
        # a browser session. Verify the normal session claims at this leaf.
        cookie_name = os.getenv("AOITALK_SESSION_COOKIE_NAME", "aoitalk_session").strip() or "aoitalk_session"
        next_cookie = request.cookies.get(cookie_name)
        if next_cookie:
            try:
                payload = jwt.decode(
                    next_cookie, os.environ.get("NEXTAUTH_SECRET", ""),
                    algorithms=["HS256"], options={"require": ["exp", "sub"]},
                )
                if "purpose" in payload or payload.get("password_reset_required") is not False:
                    raise ValueError("Not a normal browser session")
            except (jwt.PyJWTError, ValueError):
                raise HTTPException(status_code=403, detail="Owner session required")
        cookie_user = await ctx.get_user_from_request(Request(cookie_scope))
        if not cookie_user or str(cookie_user.get("id")) != str(user_id):
            raise HTTPException(status_code=403, detail="Owner session required")

    @router.get("/users/me/settings")
    async def get_user_settings(
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            user = await UserRepository.get_by_id(session, user_id)
            if not user:
                raise HTTPException(status_code=404, detail="User not found")
            settings = await sanitize_clip_ingest_settings(
                session,
                user_id,
                dict(user.user_settings) if isinstance(user.user_settings, dict) else {},
            )
            return {**_settings_response(settings, user_id), "avatar_url": user._avatar_url()}
        finally:
            await session.close()

    @router.patch("/users/me/settings")
    async def update_user_settings(
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Settings patch must be an object")
        updates = dict(body)
        appearance_changed = bool(APPEARANCE_KEYS.intersection(updates))
        validate_appearance_patch(updates)
        # edition:personal begin crowdworks
        if "crowdworks_applicant_profile" in updates:
            # This existing settings key is private to the authenticated owner;
            # it is a string limited to 2,000 characters (empty clears it).
            # Resolve only the browser cookie independently of service headers.
            await _require_owner_session(request, user_id)
            value = updates["crowdworks_applicant_profile"]
            if not isinstance(value, str) or len(value) > 2000:
                raise HTTPException(status_code=422, detail="crowdworks_applicant_profile must be a string of at most 2000 characters")
        # edition:personal end crowdworks
        if "cloud_masking" in updates:
            # 保護を外す操作になりうるので、本人のブラウザ操作に限る。
            await _require_owner_session(request, user_id)
            updates = dict(updates)
            masking = updates.pop("cloud_masking")
            if not isinstance(masking, dict) or set(masking) != {"enabled"} or type(masking["enabled"]) is not bool:
                raise HTTPException(status_code=422, detail="cloud_masking must be {\"enabled\": true|false}")
            config = getattr(service, "config", None)
            if config is None or not await asyncio.to_thread(
                set_user_preference, config, str(user_id), masking["enabled"]
            ):
                raise HTTPException(status_code=503, detail="設定を保存できませんでした")

        if "custom_instructions" in updates:
            raw_custom = updates["custom_instructions"]
            if raw_custom is None:
                updates = dict(updates)
                updates["custom_instructions"] = ""
            elif not isinstance(raw_custom, str):
                raise HTTPException(
                    status_code=422,
                    detail="custom_instructions must be a string",
                )
            elif len(raw_custom) > 8000:
                raise HTTPException(
                    status_code=422,
                    detail="custom_instructions must be at most 8000 characters",
                )
            else:
                updates = dict(updates)
                updates["custom_instructions"] = raw_custom.strip()
        if "account_lifecycle" in updates:
            raise HTTPException(
                status_code=400,
                detail="account_lifecycle is managed by the administrator",
            )

        # Hold the replacement out of the patch until the locked row is available.
        # Legacy clients still submit just the snippets array.
        expected = replacement = None
        if "expected_snippets" in updates or "expected_snippet_owner" in updates:
            if updates.pop("expected_snippet_owner", None) != str(user_id):
                raise HTTPException(409, "利用者が切り替わりました。設定を開き直してください。")
            expected = updates.pop("expected_snippets", None)
            replacement = updates.pop("snippets", None)
            if not isinstance(expected, list) or not isinstance(replacement, list) or not all(
                isinstance(item, dict) and isinstance(item.get("prefix"), str)
                and isinstance(item.get("body"), str) for item in replacement
            ):
                raise HTTPException(422, "スニペットの形式を確認してください。")

        room_update = persona().take_settings_update(updates, str(user_id))
        guide_patch = None
        if ONBOARDING_GUIDE_KEY in updates:
            # Per-user first-login guide state: strictly validated partial
            # patch; merged against the locked row below so stale tabs cannot
            # roll back a completed or skipped guide.
            try:
                parsed_guide_patch = validate_onboarding_guide_patch(updates[ONBOARDING_GUIDE_KEY])
            except OnboardingGuideValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            updates = dict(updates)
            del updates[ONBOARDING_GUIDE_KEY]
            if parsed_guide_patch:
                guide_patch = parsed_guide_patch

        session = await get_db_manager().get_session()
        try:
            async with session.begin():
                async def sanitize(merged: dict):
                    if room_update is not None:
                        room_update.apply_locked(merged)
                    merged = await sanitize_clip_ingest_settings(session, user_id, merged)
                    if expected is not None:
                        stored = merged.get("snippets")
                        if (stored if stored is not None else []) != expected:
                            raise HTTPException(409, "他の端末でスニペットが変更されました。再読み込みしてください。")
                        merged["snippets"] = replacement
                    if guide_patch is not None:
                        merged = apply_onboarding_guide_patch(merged, guide_patch)
                    return merged

                user = await UserRepository.patch_user_settings(
                    session=session,
                    user_id=user_id,
                    patch=updates,
                    commit=False,
                    transform=sanitize,
                )
                if not user:
                    raise HTTPException(status_code=404, detail="User not found")
                merged = dict(user.user_settings or {})
            if appearance_changed:
                await publish_person_change(get_db_manager, getattr(ctx, 'person_broadcaster', None), user_id)
            return _settings_response(merged, user_id)
        finally:
            await session.close()

    @router.post("/notifications/{notification_id}/read")
    async def mark_notification_read(
        notification_id: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        _check_push_owner(request, user_id)
        session = await get_db_manager().get_session()
        try:
            return await service.mark_notification_read(
                session,
                user_id=user_id,
                notification_id=parse_uuid_or_400(notification_id, "notification_id"),
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.post("/notifications/read-all")
    async def mark_all_notifications_read(
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            count = await service.mark_all_notifications_read(
                session, user_id=user_id
            )
            return {"success": True, "count": count}
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.get("/projects/{project_id}/notification-settings")
    async def get_notification_settings(
        project_id: str,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            parsed_project_id = parse_uuid_or_400(project_id, "project_id")
            await service.require_project_permission(
                session,
                project_id=parsed_project_id,
                user_id=user_id,
                permission="manage_settings",
            )
            setting = await service.get_or_create_notification_setting(
                session, project_id=parsed_project_id
            )
            return setting.to_dict()
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()

    @router.patch("/projects/{project_id}/notification-settings")
    async def update_notification_settings(
        project_id: str,
        payload: NotificationSettingsPayload,
        request: Request,
        _auth=Depends(require_auth_dependency),
    ):
        user_id, _ = await _get_current_user(request)
        session = await get_db_manager().get_session()
        try:
            return await service.update_notification_setting(
                session,
                user_id=user_id,
                project_id=parse_uuid_or_400(project_id, "project_id"),
                # edition:personal begin voice
                discord_webhook_url=payload.discord_webhook_url,
                # edition:personal end voice
                default_reminder_offsets=payload.default_reminder_offsets,
                notify_overdue=payload.notify_overdue,
            )
        except TaskManagementError as exc:
            raise _translate_service_error(exc)
        finally:
            await session.close()
