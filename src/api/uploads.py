"""Resumable byte uploads and multipart publication for authenticated users."""

from __future__ import annotations

import asyncio
import shutil
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import aiofiles
from filelock import AsyncFileLock
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..services.upload_staging import Staging, album_upload_directory, workspace_upload_directory
from .operations import Application, Depends
from .router_helpers import (
    await_task_completion_before_cancellation, cookie_auth_dependency,
    restart_work_admission_dependency,
)


@dataclass(frozen=True)
class UploadSource:
    path: Path
    name: str
    size: int
    content_type: str | None
    relative_path: str


def _spool(file: UploadFile, path: Path) -> int:
    with path.open("xb") as target:
        shutil.copyfileobj(file.file, target, length=1024 * 1024)
        return target.tell()


@asynccontextmanager
async def upload_source(request: Request, owner: UUID | str, *, directory: Path):
    """Hold the identity lock until the caller has published or rejected the file."""
    async with request.form() as form:
        file = form.get("file")
        identifier = form.get("upload_id")
        relative = form.get("relative_path", "")
        if not isinstance(relative, str) or (file is None) == (identifier is None):
            raise HTTPException(400, "Expected file or upload_id")
        if isinstance(file, UploadFile):
            stage = Staging(directory, owner, uuid4())
            async with AsyncFileLock(str(stage.lock)):
                try:
                    size = await await_task_completion_before_cancellation(
                        asyncio.to_thread(_spool, file, stage.part)
                    )
                    yield UploadSource(stage.part, file.filename or "unnamed_file", size,
                                       file.content_type, relative)
                finally:
                    stage.discard()
            return

        name = form.get("name")
        mime = form.get("content_type") or None
        if not isinstance(name, str) or not name or (mime is not None and not isinstance(mime, str)):
            raise HTTPException(400, "Invalid upload metadata")
        try:
            stage = Staging(directory, owner, UUID(str(identifier)))
        except ValueError as exc:
            raise HTTPException(400, "Invalid upload_id") from exc
        async with AsyncFileLock(str(stage.lock)):
            if not stage.total.is_file() or not stage.part.is_file():
                raise HTTPException(404, "Upload not found")
            size = stage.part.stat().st_size
            if str(size) != stage.total.read_text(encoding="ascii"):
                raise HTTPException(409, "Upload incomplete")
            try:
                yield UploadSource(stage.part, name, size, mime, relative)
            except BaseException:
                # Keep an unpublished upload for a retry (e.g. overwrite confirmation).
                if not stage.part.exists():
                    stage.total.unlink(missing_ok=True)
                raise
            else:
                stage.discard()


def register_upload_routes(app: Application, server: Any) -> None:
    auth = cookie_auth_dependency(server._enforce_cookie_auth)
    admission = restart_work_admission_dependency(server)

    async def staging(request: Request, upload_id: UUID, root_id: str | None, album: bool):
        if root_id is not None:
            from .routes.storage_root_routes import storage_upload_directory

            directory, owner = await storage_upload_directory(server, request, root_id)
        else:
            info = await server._get_user_info_from_request(request)
            if not info or not info.get("id"):
                raise HTTPException(401, "認証が必要です。")
            owner = UUID(str(info["id"]))
            resolve = album_upload_directory if album else workspace_upload_directory
            directory = resolve(server._resolve_workspace_root())
        return Staging(directory, owner, upload_id)

    @app.put("/api/uploads/{upload_id}")
    async def append_upload(
        upload_id: UUID, request: Request, offset: int, total: int,
        root_id: str | None = None, album: bool = False,
        _: None = Depends(auth), _work: None = Depends(admission),
    ):
        stage = await staging(request, upload_id, root_id, album)
        async with AsyncFileLock(str(stage.lock)):
            part = stage.part
            received = part.stat().st_size if part.exists() else 0
            if offset != received:
                return JSONResponse({"received": received}, status_code=409)
            if total < received:
                raise HTTPException(400, "Invalid total")
            if stage.total.exists():
                if stage.total.read_text(encoding="ascii") != str(total):
                    raise HTTPException(400, "Inconsistent total")
            else:
                stage.total.write_text(str(total), encoding="ascii")
            async with aiofiles.open(part, "ab") as target:
                async for chunk in request.stream():
                    if received + len(chunk) > total:
                        await target.truncate(offset)
                        raise HTTPException(400, "Upload exceeds declared total")
                    if chunk:
                        await target.write(chunk)
                        received += len(chunk)
            return {"received": received}

    @app.delete("/api/uploads/{upload_id}", status_code=204)
    async def cancel_upload(
        upload_id: UUID, request: Request, root_id: str | None = None, album: bool = False,
        _: None = Depends(auth), _work: None = Depends(admission),
    ):
        stage = await staging(request, upload_id, root_id, album)
        async with AsyncFileLock(str(stage.lock)):
            stage.discard()
        return Response(status_code=204)
