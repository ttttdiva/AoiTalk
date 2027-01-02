"""
グループチャット API ルート

人を招待して共有する会話（任意で AI の参加者を含む）の
作成・招待・退席と応答生成を提供する。
"""

import logging
from datetime import UTC, datetime
from typing import List, Optional
from uuid import UUID

from src.api.operations import Operations, Depends
from ..persona_slot import current as persona
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select, update as sa_update

logger = logging.getLogger(__name__)


def _parse_project_id(value: str | None) -> UUID | None:
    """Normalize a project query/body value without raising an existence oracle."""

    raw = str(value or "").strip()
    if not raw or raw.casefold() in {"none", "all"}:
        return None
    try:
        return UUID(raw)
    except (TypeError, ValueError, AttributeError):
        return None


def _looks_like_builtin_masking_token(value: object) -> bool:
    """Detect a literal token for fail-closed partial-worker behavior."""

    if not isinstance(value, str):
        return False
    parts = value.strip().split(None, 1)
    return bool(parts and parts[0].casefold() == "/masking")


# ── リクエストモデル ──


class CreateGroupSessionRequest(BaseModel):
    """グループセッション作成リクエスト"""

    character_names: List[str] = []
    title: str = ""
    user_ids: List[str] = []
    agent_ids: List[str] = []
    project_id: Optional[str] = None


class InviteGroupUsersRequest(BaseModel):
    """Users to add to an existing group.

    ``detach_project`` unlinks the conversation from its Project in the same
    transaction as the invitation, so users without access to that Project can
    be invited.  It mirrors "start without the Project" at group creation.
    """

    user_ids: List[str]
    detach_project: bool = False


class GroupRespondRequest(BaseModel):
    """グループ応答生成リクエスト"""

    message: str
    strategy: str = "round_robin"


# ── ファクトリ関数 ──


def _parse_pagination(request: Request | None) -> tuple[int, int]:
    """Parse limit/offset query values with safe bounds."""
    params = request.query_params if request is not None else {}
    try:
        limit = int(str(params.get("limit") or "200").strip())
    except (TypeError, ValueError):
        limit = 200
    try:
        offset = int(str(params.get("offset") or "0").strip())
    except (TypeError, ValueError):
        offset = 0
    return max(1, min(limit, 500)), max(0, offset)


TITLE_MAX_LENGTH = 255
TITLE_MEMBER_LIMIT = 3


def _people_title(names: list[str]) -> str:
    """参加者名から、題名を指定しない会話の名前を作る。"""

    shown = "、".join(names[:TITLE_MEMBER_LIMIT])
    rest = len(names) - TITLE_MEMBER_LIMIT
    return (shown + (f" ほか{rest}名" if rest > 0 else ""))[:TITLE_MAX_LENGTH]


def _directory_user(
    user,
    *,
    eligible: bool,
    ineligible_reason: str | None = None,
) -> dict:
    """Minimal directory DTO: no email, role, settings or other attributes."""
    entry = {
        "id": str(user.id),
        "username": user.username,
        "display_name": user.display_name or user.username,
        "eligible": eligible,
    }
    if not eligible and ineligible_reason:
        entry["ineligible_reason"] = ineligible_reason
    return entry


def create_group_chat_router(
    require_auth,
    get_current_user,
    config=None,
    masking_handler=None,
    chat_admission_dependency=None,
) -> Operations:
    """グループチャットルーターを作成する。

    Args:
        require_auth: 認証依存関数
        get_current_user: リクエストからユーザー情報を取得する関数
        config: アプリケーション設定
        masking_handler: Optional trusted server-owned ``/masking`` handler.
            The main WebChatServer supplies its request-bound helper here so
            this legacy group endpoint cannot route a masking turn through a
            GroupChatManager/provider.  Keeping it optional preserves import
            compatibility for small test/embedding routers.
        chat_admission_dependency: Optional authenticated conversation
            admission dependency shared with admin restart.

    Returns:
        APIRouter
    """
    router = Operations(prefix="/api/conversations", tags=["group-chat"])
    require_group_chat_admission = chat_admission_dependency or require_auth

    # リポジトリの利用可否
    try:
        from ..memory.conversation_repository import ConversationRepository

        REPO_AVAILABLE = True
    except ImportError:
        REPO_AVAILABLE = False
        logger.warning("ConversationRepository が利用できません")

    async def _current_user(request: Request) -> dict:
        user_info = get_current_user(request)
        if hasattr(user_info, "__await__"):
            user_info = await user_info
        return user_info or {"id": "default_user", "username": "default_user"}

    def _display_name(user_info: dict) -> str:
        return str(
            user_info.get("display_name")
            or user_info.get("username")
            or user_info.get("id")
            or "default_user"
        )

    # ─── POST /api/conversations/group ─── グループセッション作成 ───

    @router.get("/participants/users")
    async def list_group_user_candidates(
        _: None = Depends(require_auth),
        request: Request = None,
    ):
        """Return active users that can be invited to a shared chat.

        Project-less: every active user (except the caller) is eligible.
        Project-scoped: every active user is returned with an eligibility
        flag.  Only the project owner or a member with project ``write``
        permission can fully take part (read + send), because
        ``user_has_session_write_access`` requires project write.  Users
        with read-only or no project access are listed with a reason so
        the client can explain and offer to start without the project.
        An empty list and a fetch failure are distinct: failures return
        500, while a project the caller cannot read returns an empty
        list with ``project_readable`` false.
        """
        from ..memory.database import get_database_manager
        from ..memory.models import Project, User
        from ..memory.project_repository import ProjectRepository
        from ..services.project_permissions import (
            has_effective_project_permission,
        )

        current = await _current_user(request)
        project_id = _parse_project_id(
            request.query_params.get("project_id") if request else None
        )
        limit, offset = _parse_pagination(request)
        actor_id_str = str(current.get("id") or "")

        db_manager = get_database_manager()
        db_session = await db_manager.get_session()
        try:
            try:
                actor_uuid = UUID(actor_id_str)
            except (TypeError, ValueError, AttributeError):
                actor_uuid = None
            conditions = [User.is_active.is_(True)]
            if actor_uuid is not None:
                conditions.append(User.id != actor_uuid)
            total = int(
                await db_session.scalar(
                    select(func.count()).select_from(User).where(*conditions)
                )
                or 0
            )
            user_result = await db_session.execute(
                select(User)
                .where(*conditions)
                .order_by(User.username)
                .limit(limit)
                .offset(offset)
            )
            users = list(user_result.scalars().all())

            if project_id is None:
                entries = [
                    _directory_user(user, eligible=True) for user in users
                ]
                return JSONResponse(
                    {
                        "users": entries,
                        "total": total,
                        "limit": limit,
                        "offset": offset,
                        "has_more": offset + len(entries) < total,
                        "project_id": None,
                        "project_readable": True,
                    }
                )

            if actor_uuid is None:
                return JSONResponse(
                    {"detail": "アクセス拒否"}, status_code=403
                )
            project = await db_session.get(Project, project_id)
            project_readable = (
                project is not None
                and project.deleted_at is None
                and await ProjectRepository.has_permission(
                    db_session,
                    project_id=project_id,
                    user_id=actor_uuid,
                    permission="read",
                )
            )
            if not project_readable:
                # The actor lost project access (or the project is gone).
                # The full active directory is still returned so every
                # user can be selected; the client offers an explicit
                # "start without the project" path instead.  No project
                # metadata is exposed here.
                entries = [
                    _directory_user(user, eligible=True) for user in users
                ]
                return JSONResponse(
                    {
                        "users": entries,
                        "total": total,
                        "limit": limit,
                        "offset": offset,
                        "has_more": offset + len(entries) < total,
                        "project_id": str(project_id),
                        "project_readable": False,
                    }
                )
            entries = []
            for user in users:
                member = await ProjectRepository.get_member(
                    db_session, project_id, user.id
                )
                member_permissions = (
                    getattr(member, "permissions", None)
                    if member is not None
                    else None
                )
                # Same policy as ProjectRepository.has_permission, applied
                # to the already-fetched member row so the eligibility
                # check costs one query per user, not two.
                if has_effective_project_permission(
                    user_id=user.id,
                    user_role=getattr(user, "role", None),
                    project_owner_id=project.owner_id,
                    member_permissions=member_permissions,
                    permission="write",
                ):
                    entries.append(_directory_user(user, eligible=True))
                elif has_effective_project_permission(
                    user_id=user.id,
                    user_role=getattr(user, "role", None),
                    project_owner_id=project.owner_id,
                    member_permissions=member_permissions,
                    permission="read",
                ):
                    entries.append(
                        _directory_user(
                            user,
                            eligible=False,
                            ineligible_reason=(
                                "このProjectの読取権限のみです（送信できません）"
                            ),
                        )
                    )
                else:
                    entries.append(
                        _directory_user(
                            user,
                            eligible=False,
                            ineligible_reason="このProjectのアクセス権がありません",
                        )
                    )
            return JSONResponse(
                {
                    "users": entries,
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "has_more": offset + len(entries) < total,
                    "project_id": str(project_id),
                    "project_readable": True,
                }
            )
        except Exception as e:
            logger.warning("ユーザー候補取得に失敗: %s", e)
            return JSONResponse(
                {"detail": "ユーザー候補の取得に失敗しました"},
                status_code=500,
            )
        finally:
            await db_session.close()

    @router.post("/{session_id}/participants/users")
    async def invite_group_users(
        session_id: str,
        payload: InviteGroupUsersRequest,
        _: None = Depends(require_auth),
        request: Request = None,
    ):
        """Add active users atomically while retaining existing participant roles."""
        from ..memory.database import get_database_manager
        from ..memory.models import ConversationParticipant, ConversationSession, User
        from ..memory.project_repository import ProjectRepository

        current = await _current_user(request)
        try:
            actor_id = UUID(str(current.get("id") or ""))
            conversation_id = UUID(session_id)
            user_ids = list(dict.fromkeys(str(UUID(str(value))) for value in payload.user_ids))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=404, detail="アクセス拒否")
        if not user_ids:
            raise HTTPException(status_code=400, detail="招待するユーザーを選択してください")

        db = await get_database_manager().get_session()
        try:
            result = await db.execute(
                select(ConversationSession)
                .where(ConversationSession.id == conversation_id)
                .with_for_update()
            )
            conversation = result.scalar_one_or_none()
            if conversation is None or conversation.deleted_at is not None or not conversation.is_group_chat:
                raise HTTPException(status_code=404, detail="アクセス拒否")

            result = await db.execute(
                select(ConversationParticipant).where(
                    ConversationParticipant.session_id == conversation_id,
                    ConversationParticipant.participant_type == "user",
                ).with_for_update()
            )
            participants = {row.participant_id: row for row in result.scalars().all()}
            actor = participants.get(str(actor_id))
            if not (
                current.get("role") == "admin"
                or str(conversation.user_id) == str(actor_id)
                or (actor and actor.status == "joined" and actor.role in {"owner", "admin"})
            ):
                raise HTTPException(status_code=404, detail="アクセス拒否")

            # Only the conversation owner / admin reaches this point (checked
            # above), which is exactly who may unlink the Project.  Detaching
            # does not need Project access: the actor may have lost it, and
            # leaving the Project is how the group becomes usable again.
            project_id = conversation.project_id
            detach_project = bool(payload.detach_project) and project_id is not None
            if project_id is not None and not detach_project:
                # Project membership mutations take this same lock.  Check
                # permissions only after obtaining it, and hold it to commit.
                project = await ProjectRepository.get_by_id_for_update(db, project_id)
                if project is None or project.deleted_at is not None or not await ProjectRepository.has_permission(
                    db, project_id=project_id, user_id=actor_id, permission="write"
                ):
                    raise HTTPException(status_code=404, detail="アクセス拒否")
            elif detach_project:
                # Same lock as Project membership mutations, so a concurrent
                # Project change cannot interleave with the unlink.
                await ProjectRepository.get_by_id_for_update(db, project_id)

            users = []
            for user_id in user_ids:
                user = await db.get(User, UUID(user_id))
                if user is None or not user.is_active:
                    raise HTTPException(status_code=404, detail="アクセス拒否")
                if (
                    project_id is not None
                    and not detach_project
                    and not await ProjectRepository.has_permission(
                        db, project_id=project_id, user_id=user.id, permission="write"
                    )
                ):
                    raise HTTPException(status_code=404, detail="アクセス拒否")
                users.append(user)

            added = []
            for user in users:
                user_id = str(user.id)
                participant = participants.get(user_id)
                if participant is None:
                    db.add(ConversationParticipant(
                        session_id=conversation_id,
                        participant_type="user",
                        participant_id=user_id,
                        display_name=user.display_name or user.username or user_id,
                        role="member",
                        status="joined",
                        auto_respond=False,
                    ))
                    added.append(user_id)
                elif participant.status != "joined":
                    participant.status = "joined"
                    participant.role = "member"
                    added.append(user_id)
            if detach_project:
                conversation.project_id = None
            if added:
                # An old group must surface in a new member's first page.
                # The session row is locked above, so this cannot overwrite a
                # later activity time written by a concurrent sender.
                now = datetime.now(UTC).replace(tzinfo=None)
                if conversation.last_activity is None or conversation.last_activity < now:
                    conversation.last_activity = now
            await db.commit()
            return {
                "success": True,
                "added_user_ids": added,
                "project_detached": detach_project,
            }
        except Exception:
            await db.rollback()
            raise
        finally:
            await db.close()

    @router.delete("/{session_id}/participants/me")
    async def leave_group_session(
        session_id: str,
        _: None = Depends(require_auth),
        request: Request = None,
    ):
        """Leave a shared conversation.  The creator deletes it instead."""
        from ..memory.database import get_database_manager
        from ..memory.models import ConversationParticipant, ConversationSession

        current = await _current_user(request)
        try:
            actor_id = UUID(str(current.get("id") or ""))
            conversation_id = UUID(session_id)
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=404, detail="アクセス拒否")

        db = await get_database_manager().get_session()
        try:
            result = await db.execute(
                select(ConversationSession)
                .where(ConversationSession.id == conversation_id)
                .with_for_update()
            )
            conversation = result.scalar_one_or_none()
            if conversation is None or conversation.deleted_at is not None or not conversation.is_group_chat:
                raise HTTPException(status_code=404, detail="アクセス拒否")
            result = await db.execute(
                select(ConversationParticipant).where(
                    ConversationParticipant.session_id == conversation_id,
                    ConversationParticipant.participant_type == "user",
                    ConversationParticipant.participant_id == str(actor_id),
                ).with_for_update()
            )
            participant = result.scalar_one_or_none()
            if participant is None or participant.status != "joined":
                raise HTTPException(status_code=404, detail="アクセス拒否")
            if str(conversation.user_id) == str(actor_id) or participant.role == "owner":
                raise HTTPException(
                    status_code=409,
                    detail="会話を作成した人は退席できません。会話を削除してください。",
                )
            participant.status = "left"
            await db.commit()
            return {"success": True}
        except Exception:
            await db.rollback()
            raise
        finally:
            await db.close()

    @router.post("/group")
    async def create_group_session(
        payload: CreateGroupSessionRequest,
        _: None = Depends(require_auth),
        request: Request = None,
    ):
        """グループチャットセッションを作成する"""
        if not REPO_AVAILABLE:
            raise HTTPException(status_code=503, detail="データベースが利用できません")

        try:
            user_info = await _current_user(request)
            user_id = str(user_info.get("id") or "default_user")
            try:
                actor_uuid = UUID(user_id)
            except (TypeError, ValueError, AttributeError) as exc:
                raise HTTPException(status_code=403, detail="アクセス拒否") from exc

            # Parse every invited user ID once into its canonical UUID
            # string.  The same list is used for the participant count,
            # validation and participant creation, so a UUID written in
            # another notation (no hyphens, upper-case) is the same user
            # everywhere: self is excluded and duplicates collapse.
            # user_ids=[self] alone is one person, not a group.
            effective_characters = {
                name
                for name in payload.character_names
                if name and str(name).strip()
            }
            actor_canonical = str(actor_uuid)
            invited_canonical: list[str] = []
            seen_canonical: set[str] = set()
            has_malformed_user_id = False
            for invited in payload.user_ids:
                if not invited or str(invited).strip() == "":
                    continue
                try:
                    canonical = str(UUID(str(invited)))
                except (TypeError, ValueError, AttributeError):
                    has_malformed_user_id = True
                    continue
                if canonical == actor_canonical or canonical in seen_canonical:
                    continue
                seen_canonical.add(canonical)
                invited_canonical.append(canonical)
            effective_agents = {
                agent_id
                for agent_id in payload.agent_ids
                if agent_id and str(agent_id).strip()
            }
            if (
                len(effective_characters)
                + len(invited_canonical)
                + len(effective_agents)
                + 1
                < 2
            ):
                raise HTTPException(
                    status_code=400,
                    detail="グループチャットには2名以上の参加者が必要です",
                )

            # Validate the Project scope and every invited user before any
            # conversation row is created.  Project-less sessions may
            # invite any active user; project-scoped sessions additionally
            # require project ``write`` (or ownership) so an invited user
            # can both read and send.  A read-only member would be invited
            # but unable to send, so read alone is not enough.  Failures
            # use 404 without naming the user, so a failed lookup does not
            # become an existence oracle.
            normalized_project_uuid = _parse_project_id(payload.project_id)
            normalized_project_id = (
                str(normalized_project_uuid)
                if normalized_project_uuid is not None
                else None
            )
            from ..memory.database import get_database_manager
            from ..memory.models import Project, User
            from ..memory.project_repository import ProjectRepository

            db_manager = get_database_manager()
            db_session = await db_manager.get_session()
            repo = ConversationRepository(db_session)
            project = None
            if normalized_project_uuid is not None:
                project = await db_session.get(Project, normalized_project_uuid)
                if project is None or project.deleted_at is not None:
                    raise HTTPException(status_code=404, detail="アクセス拒否")
                if not await ProjectRepository.has_permission(
                    db_session,
                    project_id=normalized_project_uuid,
                    user_id=actor_uuid,
                    permission="write",
                ):
                    raise HTTPException(status_code=404, detail="アクセス拒否")

            # A malformed ID is rejected here (after the 400 count check,
            # so a payload of only malformed IDs is still 400).
            if has_malformed_user_id:
                raise HTTPException(status_code=404, detail="アクセス拒否")
            invited_display_names: dict[str, str] = {}
            for invited_user_id in invited_canonical:
                invited_uuid = UUID(invited_user_id)
                invited_user = await db_session.get(User, invited_uuid)
                if invited_user is None or not bool(getattr(invited_user, "is_active", False)):
                    raise HTTPException(status_code=404, detail="アクセス拒否")
                invited_display_names[invited_user_id] = str(
                    invited_user.display_name
                    or invited_user.username
                    or invited_user_id
                )
                if normalized_project_uuid is not None and not await ProjectRepository.has_permission(
                    db_session,
                    project_id=normalized_project_uuid,
                    user_id=invited_uuid,
                    permission="write",
                ):
                    raise HTTPException(status_code=404, detail="アクセス拒否")

            # セッションの作成（character_name は先頭キャラを代表値として使用）
            primary_character = payload.character_names[0] if payload.character_names else "group"
            title = payload.title.strip()[:TITLE_MAX_LENGTH]
            if not title and not effective_characters and invited_canonical:
                title = _people_title(
                    [_display_name(user_info), *invited_display_names.values()]
                )
            session = await repo.create_session(
                user_id=user_id,
                character_name=primary_character,
                title=title,
                project_id=normalized_project_id,
            )
            await repo.ensure_participant(
                str(session.id),
                "user",
                user_id,
                display_name=_display_name(user_info),
                role="owner",
                status="joined",
            )

            from ..memory.models import ConversationSession
            # グループチャットフラグと担当の一覧を更新
            stmt = (
                sa_update(ConversationSession)
                .where(ConversationSession.id == session.id)
                .values(
                    is_group_chat=True,
                    group_character_names=payload.character_names,
                )
            )
            await db_session.execute(stmt)
            await db_session.commit()

            for invited_user_id in invited_canonical:
                await repo.ensure_participant(
                    str(session.id),
                    "user",
                    invited_user_id,
                    display_name=invited_display_names.get(
                        invited_user_id, invited_user_id
                    ),
                    role="member",
                    status="joined",
                )

            for agent_id in dict.fromkeys(payload.agent_ids):
                if agent_id:
                    await repo.ensure_participant(
                        str(session.id),
                        "agent",
                        agent_id,
                        display_name=agent_id,
                        role="member",
                        status="joined",
                        auto_respond=True,
                    )

            # 担当の参加と最初の発言を挿入
            first_messages = await persona().add_group_members(
                repo, str(session.id), payload.character_names
            )

            # セッション情報を再取得
            updated_session = await repo.get_session_by_id(str(session.id))

            return JSONResponse(
                {
                    "success": True,
                    "session": (
                        updated_session.to_dict()
                        if updated_session
                        else session.to_dict()
                    ),
                    "first_messages": first_messages,
                }
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"グループセッション作成エラー: {e}")
            raise HTTPException(status_code=500, detail=str(e))
        finally:
            if "db_session" in locals() and db_session is not None:
                try:
                    await db_session.close()
                except Exception:
                    pass

    # ─── POST /api/conversations/{session_id}/group-respond ─── グループ応答生成 ───

    @router.post(
        "/{session_id}/group-respond",
        responses={409: {"description": "Conversation restart admission is closed"}},
    )
    async def group_respond(
        session_id: str,
        payload: GroupRespondRequest,
        _: None = Depends(require_group_chat_admission),
        request: Request = None,
    ):
        """グループチャットの応答を生成する"""
        if not REPO_AVAILABLE:
            raise HTTPException(status_code=503, detail="データベースが利用できません")

        try:
            user_info = await _current_user(request)
            user_id = str(user_info.get("id") or "default_user")
            try:
                actor_uuid = UUID(user_id)
            except (TypeError, ValueError, AttributeError) as exc:
                raise HTTPException(status_code=403, detail="アクセス拒否") from exc

            from ..memory.database import get_database_manager
            from ..memory.project_repository import ProjectRepository

            db_manager = get_database_manager()
            db_session = await db_manager.get_session()
            repo = ConversationRepository(db_session)
            session = await repo.get_session_by_id(session_id)

            if not session:
                raise HTTPException(
                    status_code=404, detail="セッションが見つかりません"
                )
            if not await repo.user_has_session_write_access(session_id, user_id):
                raise HTTPException(status_code=403, detail="アクセス拒否")
            if getattr(session, "project_id", None) is not None:
                try:
                    project_uuid = UUID(str(session.project_id))
                except (TypeError, ValueError, AttributeError) as exc:
                    raise HTTPException(status_code=403, detail="アクセス拒否") from exc
                if not await ProjectRepository.has_permission(
                    db_session,
                    project_id=project_uuid,
                    user_id=actor_uuid,
                    permission="write",
                ):
                    raise HTTPException(status_code=403, detail="アクセス拒否")
            if not session.is_group_chat:
                raise HTTPException(
                    status_code=400,
                    detail="このセッションはグループチャットではありません",
                )

            # This endpoint predates the shared WebSocket/REST dispatch path.
            # Keep the same trusted built-in boundary here: a literal
            # ``/masking`` request must never be persisted as an ordinary
            # group turn or sent to GroupChatManager.  Auth/session/project
            # ACL checks above deliberately run first.
            try:
                from ..services.masking_service import parse_masking_command

                masking_command = parse_masking_command(payload.message)
            except Exception:
                masking_command = None
            if masking_command is None and _looks_like_builtin_masking_token(
                payload.message
            ):
                # A literal server-owned command must never degrade into a
                # GroupChatManager/provider turn when an older worker lacks
                # the canonical parser.
                raise HTTPException(
                    status_code=503,
                    detail="Masking operation is not ready",
                )
            if masking_command is not None:
                if not callable(masking_handler):
                    raise HTTPException(
                        status_code=503,
                        detail="Masking operation is not ready",
                    )
                # ``db_session`` is held only for the ACL read above.  Close
                # it before the request-bound helper opens its own persistence
                # unit; this also prevents a response write from observing a
                # stale transaction snapshot on SQLite.
                try:
                    await db_session.close()
                except Exception:
                    pass
                try:
                    result = await masking_handler(
                        {
                            "message": payload.message,
                            "session_id": session_id,
                            "project_id": (
                                str(getattr(session, "project_id", None))
                                if getattr(session, "project_id", None)
                                else None
                            ),
                            "_sender_user_id": user_id,
                            "_sender_display_name": _display_name(user_info),
                            "attachments": [],
                        },
                        masking_command,
                    )
                except PermissionError as exc:
                    logger.warning("Group masking authorization failed")
                    raise HTTPException(status_code=403, detail="アクセス拒否") from exc
                except ValueError as exc:
                    logger.warning("Group masking validation failed")
                    raise HTTPException(
                        status_code=400,
                        detail="Invalid masking request",
                    ) from exc
                except Exception as exc:
                    # Masking errors may include source-path details from the
                    # local transformer.  Never expose those through this
                    # legacy endpoint's generic exception handler.
                    logger.warning("Group masking operation failed")
                    raise HTTPException(
                        status_code=500,
                        detail="Masking operation failed",
                    ) from exc
                safe_result = result if isinstance(result, dict) else {}
                return JSONResponse(
                    {
                        # The helper's success flag is a protocol boolean;
                        # truthy strings from a legacy/fake response must not
                        # turn an unverified projection into a success.
                        "success": safe_result.get("success") is True,
                        "responses": [
                            {
                                # Keep the legacy response envelope usable by
                                # clients that render only ``responses``.
                                # ``message``/``attachments`` come from the
                                # trusted helper and contain the masked
                                # projection only.
                                "content": str(safe_result.get("message") or ""),
                                "character_slug": "masking",
                                "character_name": "Masking / マスキング",
                                "attachments": list(
                                    safe_result.get("attachments") or []
                                ),
                            }
                        ],
                        "masking": safe_result,
                    },
                    status_code=200,
                )

            # ユーザーメッセージを保存
            source_message = await repo.add_message(
                session_id=session_id,
                role="user",
                content=payload.message,
                sender_type="user",
                sender_id=user_id,
                sender_display_name=_display_name(user_info),
            )

            # 担当のグループ応答を生成
            responses, finish_group = await persona().group_responses(
                config=config,
                names=session.group_character_names or [],
                session_context=getattr(session, "context", None),
                response_model=None,
                # Usage persistence must use the authenticated API principal
                # and the conversation's durable scope, not the manager's
                # legacy ``default_user``/NULL fallback.
                user_id=user_id,
                session_id=str(session.id),
                project_id=(
                    str(getattr(session, "project_id", None))
                    if getattr(session, "project_id", None)
                    else None
                ),
                user_message=payload.message,
                strategy=payload.strategy,
                source_message_id=str(source_message.id),
            )

            # 各応答をDBに保存
            saved_messages = []
            for resp in responses:
                saved = await repo.add_message(
                    session_id=session_id,
                    role="assistant",
                    content=resp["content"],
                    metadata={"character_name": resp["character_slug"]},
                    sender_type="character",
                    sender_id=resp["character_slug"],
                    sender_display_name=resp.get("character_name"),
                )
                saved_messages.append((resp["character_slug"], str(saved.id)))

            await finish_group(saved_messages)

            return JSONResponse(
                {
                    "success": True,
                    "responses": responses,
                }
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"グループ応答生成エラー: {e}")
            raise HTTPException(status_code=500, detail=str(e))
        finally:
            if "db_session" in locals() and db_session is not None:
                try:
                    await db_session.close()
                except Exception:
                    pass

    return router
