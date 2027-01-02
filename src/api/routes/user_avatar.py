"""Private profile pictures shared by the native HTTP clients."""
from __future__ import annotations

import logging
from pathlib import Path
from uuid import UUID, uuid4

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from ...memory.user_repository import UserRepository
from ...services.image_validation import ImageValidationError, prepare_image
from ...services.storage_roots import StorageError, assert_no_links, relative_parts
from ..operations import Depends, File, Operations
from .tasks._shared import TaskRouterContext

MAX_BYTES = 5 * 1024 * 1024
EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}
logger = logging.getLogger(__name__)


def _path(root: Path, uid: UUID, relative: str, *, create=False) -> Path:
    parts = relative_parts(relative.replace("\\", "/"))
    if len(parts) != 4 or parts[:3] != ("_users", f"user_{uid}", "avatar"):
        raise ValueError("Invalid avatar path")
    path = assert_no_links(root.joinpath(*parts), allow_missing=create)
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        assert_no_links(path.parent)
    elif not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Invalid avatar file")
    return path


def _remove(root: Path, uid: UUID, relative: str) -> None:
    try:
        _path(root, uid, relative).unlink()
    except FileNotFoundError:
        pass
    except (StorageError, ValueError, OSError):
        logger.warning("Skipped invalid or unavailable avatar during cleanup")


def _store(root: Path, uid: UUID, data: bytes, mime: str) -> str:
    try:
        _, detected, _, _ = prepare_image(data, preserve_original=True)
    except ImageValidationError as exc:
        raise HTTPException(400, "有効な画像データではありません") from exc
    if detected != mime:
        raise HTTPException(400, "画像形式が一致しません")
    relative = f"_users/user_{uid}/avatar/{uuid4()}{EXTENSIONS[mime]}"
    try:
        path = _path(root, uid, relative, create=True)
        with path.open("xb") as output:
            try:
                output.write(data)
                output.flush()
            except OSError:
                output.close()
                _remove(root, uid, relative)
                raise
    except (StorageError, ValueError, OSError) as exc:
        raise HTTPException(500, "アイコン画像を保存できませんでした") from exc
    return relative


def _read(root: Path, uid: UUID, relative: str) -> Response:
    try:
        with _path(root, uid, relative).open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
    except (StorageError, ValueError, OSError) as exc:
        raise HTTPException(404, "アイコンが見つかりません") from exc
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "アイコン画像は5MB以下にしてください")
    try:
        _, mime, _, _ = prepare_image(data, preserve_original=True)
    except ImageValidationError as exc:
        raise HTTPException(415, "有効な画像データではありません") from exc
    if mime not in EXTENSIONS:
        raise HTTPException(415, "許可されていない画像形式です")
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff",
    })


def register_avatar_routes(router: Operations, ctx: TaskRouterContext, root: Path) -> None:
    auth = ctx.require_auth_dependency

    async def owner(request: Request) -> UUID:
        uid, _ = await ctx.get_current_user(request)
        expected = request.headers.getlist("x-aoitalk-avatar-owner")
        if expected and expected != [str(uid)]:
            raise HTTPException(409, "認証状態が変わりました。設定を開き直してください")
        return uid

    async def replace(uid: UUID, relative: str | None):
        session = None
        committing = False
        try:
            session = await ctx.get_db_manager().get_session()
            async with session.begin():
                user = await UserRepository.get_by_id_locked(session, uid)
                if not user:
                    raise HTTPException(404, "ユーザーが見つかりません")
                previous = user.avatar_path
                user.avatar_path = relative
                await session.flush()
                url = user._avatar_url()
                # A failed commit acknowledgement does not prove rollback.
                committing = True
        except Exception:
            if relative and not committing:
                await run_in_threadpool(_remove, root, uid, relative)
            raise
        finally:
            if session is not None:
                await session.close()
        if previous and previous != relative:
            await run_in_threadpool(_remove, root, uid, previous)
        if previous != relative:
            from .conversation_people_routes import publish_person_change
            await publish_person_change(ctx.get_db_manager, getattr(ctx, 'person_broadcaster', None), uid)
        return {"avatar_url": url}

    @router.post("/users/me/avatar")
    async def upload_avatar(request: Request, file: UploadFile = File(...), _auth=Depends(auth)):
        uid = await owner(request)
        mime = (file.content_type or "").partition(";")[0].strip().lower()
        if mime not in EXTENSIONS:
            raise HTTPException(415, "JPEG、PNG、GIF、WebP画像のみ対応しています")
        data = await file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "アイコン画像は5MB以下にしてください")
        relative = await run_in_threadpool(_store, root, uid, data, mime)
        return await replace(uid, relative)

    @router.delete("/users/me/avatar")
    async def remove_avatar(request: Request, _auth=Depends(auth)):
        return await replace(await owner(request), None)

    @router.get("/users/{user_id}/avatar")
    async def read_avatar(request: Request, user_id: UUID, _auth=Depends(auth)):
        uid, actor = await ctx.get_current_user(request)
        if user_id != uid and actor.get("role") != "admin":
            raise HTTPException(403, "権限がありません")
        session = await ctx.get_db_manager().get_session()
        try:
            user = await UserRepository.get_by_id(session, user_id)
            relative = user.avatar_path if user else None
        finally:
            await session.close()
        if not relative:
            raise HTTPException(404, "アイコンが見つかりません")
        return await run_in_threadpool(_read, root, user_id, relative)
