"""担当の一覧・画像・切り替えの API（``register_config_routes`` から登録される）。"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ...api.character_avatars import (
    PRIVATE_AVATAR_HEADERS,
    attach_character_picker_data,
    character_avatar_owner,
)
from ...api.routes.config_routes import (
    _attach_server_timing,
    _character_lookup_http_exception,
    _load_character_catalog,
    _request_correlation_ids,
)
from ...config_errors import CharacterLookupError, CharacterNotFoundError
from ...services.character_picker_icons import read_picker_icon, read_portrait
from ...services.character_scope import (
    resolve_request_character_name,
    update_user_preferred_character,
)
from ...services.character_service import canonicalize_character_slug
from ...tools.keyword.character_manager import CharacterSwitchManager

logger = logging.getLogger("src.api.routes.config_routes")


def register(app: Any, server: Any, require_auth: Any) -> None:
    # Clients follow the opaque avatar_url returned in the catalogs.
    @app.get("/api/characters/picker-icons/{revision}.png", include_in_schema=False)
    async def get_character_picker_icon(
        revision: str,
        request: Request,
        _: None = Depends(require_auth),
    ):
        data = await read_picker_icon(await character_avatar_owner(server, request), revision)
        if data is None:
            raise HTTPException(404, "画像が見つかりません", headers=PRIVATE_AVATAR_HEADERS)
        return Response(
            data,
            media_type="image/png",
            headers={**PRIVATE_AVATAR_HEADERS, "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/api/characters/portraits/{revision}.png", include_in_schema=False)
    async def get_character_portrait(
        revision: str,
        request: Request,
        _: None = Depends(require_auth),
    ):
        data = await read_portrait(await character_avatar_owner(server, request), revision)
        if data is None:
            raise HTTPException(404, "画像が見つかりません", headers=PRIVATE_AVATAR_HEADERS)
        return Response(
            data,
            media_type="image/png",
            headers={**PRIVATE_AVATAR_HEADERS, "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/api/characters")
    async def get_characters(
        request: Request,
        _: None = Depends(require_auth),
    ):
        """Get list of available characters"""
        started_at = time.perf_counter()
        try:
            # Character catalog access ultimately performs synchronous DB work
            # through the legacy Config adapter. Run the complete projection in
            # a worker and derive legacy names from the same option list.
            characters, character_options = await asyncio.to_thread(
                _load_character_catalog,
                server.config,
            )
            character_options = await attach_character_picker_data(
                server,
                request,
                character_options,
            )
            current_character = await resolve_request_character_name(
                server,
                request,
                character_options=character_options,
            )
            if current_character:
                available_slugs = {
                    option.get("slug")
                    for option in character_options
                    if isinstance(option, dict)
                }
                if current_character not in available_slugs:
                    current_character = canonicalize_character_slug(current_character)
            else:
                current_character = ""
            return _attach_server_timing(
                JSONResponse(
                    {
                        "characters": characters,
                        "character_options": character_options,
                        "current": current_character,
                    },
                    headers=PRIVATE_AVATAR_HEADERS,
                ),
                "aoi_characters",
                started_at,
            )
        except CharacterLookupError as exc:
            logger.error(
                "Character list lookup failed: category=%s trace_id=%s request_id=%s",
                exc.category,
                exc.trace_id,
                exc.request_id or _request_correlation_ids(request)[0] or "-",
            )
            raise _character_lookup_http_exception(exc, request=request) from None
        except Exception as exc:
            # Custom/local config providers may still raise a raw DBAPI error;
            # classify it here rather than echoing ``str(exc)`` in JSON.
            logger.error(
                "Failed to get characters: exception_type=%s",
                type(exc).__name__,
            )
            raise _character_lookup_http_exception(exc, request=request) from None

    @app.post("/api/character/{character_name}")
    async def switch_character(
        character_name: str,
        request: Request,
        _: None = Depends(require_auth),
    ):
        """Switch to a different character"""
        try:
            # Validate character exists before mutating user/session state.
            char_config = await asyncio.to_thread(
                server.config.get_character_config,
                character_name,
            )
            db_character = char_config.get("_db_character", {})
            canonical_character_name = (
                str(db_character.get("slug") or character_name).strip()
            )

            auth_enabled = bool(getattr(server, "auth_enabled", True))
            is_admin = await server._is_admin_user(request)
            user_info = await server._get_user_info_from_request(request)
            user_id = str(
                (user_info or {}).get("id")
                or ("default_user" if not auth_enabled else "")
            ).strip()

            if auth_enabled is False or is_admin:
                # Keep manager callbacks on the FastAPI event-loop thread.
                # The WebSocket notifier schedules a coroutine via the running
                # loop; moving this call to ``to_thread`` would silently skip
                # that notification and allow concurrent switches to race.
                character_manager = CharacterSwitchManager()
                success = bool(
                    character_manager.switch_character(
                        character_name,
                        canonical_character_name,
                    )
                )
                if not success:
                    raise HTTPException(
                        status_code=500, detail="Failed to switch character"
                    )
            else:
                success = True

            if success:
                if auth_enabled is False or is_admin:
                    def _persist_default_character_sync() -> None:
                        if hasattr(server.config, "save_to_file"):
                            if not server.config.save_to_file(
                                "default_character", character_name
                            ):
                                raise RuntimeError("Failed to persist default_character")
                        else:
                            server.config.set("default_character", character_name)

                    await asyncio.to_thread(_persist_default_character_sync)

                    # Update server's character name
                    server.character_name = character_name

                if user_id:
                    try:
                        await update_user_preferred_character(
                            user_id,
                            canonical_character_name,
                        )
                    except Exception as exc:
                        if auth_enabled and not is_admin:
                            raise HTTPException(
                                status_code=503,
                                detail="Failed to persist preferred character",
                            ) from exc
                        logger.warning(
                            "Failed to persist preferred_character for user %s: %s",
                            user_id,
                            exc,
                        )

                # The selected header character also becomes the character for
                # the currently active normal chat session. Scenario/group
                # writing/group sessions remain isolated from the global character switch.
                session_synchronized = False
                session_sync_required = False
                try:
                    if user_info is None and auth_enabled:
                        raise PermissionError(
                            "認証済みユーザーを解決できないため、セッションを同期できません"
                        )
                    if not user_id:
                        raise PermissionError("セッション同期対象のユーザーがありません")

                    from ...memory.conversation_repository import ConversationRepository

                    repo = ConversationRepository()
                    requested_session_id = request.query_params.get("session_id")
                    target_session = None

                    def is_isolated_session(session) -> bool:
                        return bool(getattr(session, "is_group_chat", False))

                    if requested_session_id:
                        target_session = await repo.get_session_by_id(
                            requested_session_id,
                            with_messages=False,
                        )
                        if target_session is not None and (
                            str(target_session.user_id) != user_id
                            or not target_session.is_active
                            or is_isolated_session(target_session)
                        ):
                            target_session = None
                        # An explicit group/scenario/invalid session must not
                        # fall through and mutate an unrelated active session.
                        session_sync_required = target_session is not None
                    else:
                        active_sessions = await repo.get_user_sessions(
                            user_id,
                            limit=20,
                            include_inactive=False,
                        )
                        target_session = next(
                            (
                                session
                                for session in active_sessions
                                if not is_isolated_session(session)
                            ),
                            None,
                        )
                        session_sync_required = target_session is not None
                    if target_session is not None:
                        updated = await repo.update_session(
                            str(target_session.id),
                            character_name=canonical_character_name,
                            touch_activity=False,
                            actor_user_id=user_id,
                        )
                        if not updated:
                            raise RuntimeError("対象セッションを更新できませんでした")
                        session_synchronized = True
                except Exception as exc:
                    logger.warning(
                        "Failed to synchronize active conversation character: %s",
                        exc,
                    )
                    if session_sync_required or request.query_params.get("session_id"):
                        raise HTTPException(
                            status_code=503,
                            detail=(
                                "キャラクターは切り替わりましたが、現在のセッション同期に失敗しました。"
                                "ページを再読み込みして再試行してください。"
                            ),
                        ) from exc

                return JSONResponse(
                    {
                        "success": True,
                        "character": character_name,
                        "character_slug": canonical_character_name,
                        "session_synchronized": session_synchronized,
                        "persisted": True,
                        "message": f"Switched to {character_name}",
                    }
                )
            else:
                raise HTTPException(
                    status_code=500, detail="Failed to switch character"
                )

        except HTTPException:
            raise
        except CharacterNotFoundError as exc:
            raise _character_lookup_http_exception(
                exc,
                request=request,
                not_found_status=404,
            ) from None
        except CharacterLookupError as exc:
            logger.error(
                "Character lookup failed during switch: category=%s trace_id=%s request_id=%s",
                exc.category,
                exc.trace_id,
                exc.request_id or _request_correlation_ids(request)[0] or "-",
            )
            raise _character_lookup_http_exception(exc, request=request) from None
        except Exception as exc:
            # Keep unrelated switch failures generic; in particular, do not
            # echo a raw SQLAlchemy/DBAPI message that may contain a DSN.
            logger.error(
                "Failed to switch character: exception_type=%s",
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=500,
                detail="Failed to switch character",
            ) from None
