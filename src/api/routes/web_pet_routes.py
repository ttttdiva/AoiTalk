"""Web-only, server-wide pet registration. Browser preferences stay client-side."""
from __future__ import annotations

import logging
import re
from typing import Literal

from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

from ...features import Features
from ...security.handoff import interactive_owner
from ...services.web_pet_store import IMAGE_LIMIT, UPLOAD_LIMIT, PetError, delete_pet, read_pet, save_pet
from ..operations import Application

_HEADERS = {
    "Cache-Control": "private, no-store, max-age=0",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class WebPetManifest(BaseModel):
    displayName: str
    description: str
    spriteVersionNumber: Literal[2]
    spritesheetPath: str


class WebPetMetadata(BaseModel):
    revision: str
    updatedAt: str
    manifest: WebPetManifest


class WebPetResponse(BaseModel):
    pet: WebPetMetadata | None


class _PetMultipart(MultiPartParser):
    # The total stream is bounded before a parser can spool to a temporary file.
    spool_max_size = UPLOAD_LIMIT
    max_file_size = UPLOAD_LIMIT


async def _upload(request: Request) -> tuple[str, bytes]:
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data;"):
        raise PetError(415, "ペットの送信形式が不正です。")
    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.isascii() or not declared.isdigit():
            raise PetError(400, "サイズ指定が不正です。")
        if len(declared) > 16 or int(declared) > UPLOAD_LIMIT:
            raise PetError(413, "アップロードがサイズ上限を超えています。")

    async def bounded():
        # Do not let an invalid multipart prefix mask a chunked size overflow.
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > UPLOAD_LIMIT:
                raise PetError(413, "アップロードがサイズ上限を超えています。")
            body.extend(chunk)
        yield bytes(body)

    parser = _PetMultipart(
        request.headers, bounded(), max_files=1, max_fields=1, max_part_size=UPLOAD_LIMIT,
    )
    try:
        form = await parser.parse()
        manifest, image = form.get("manifest"), form.get("image")
        if (len(form.multi_items()) != 2 or not isinstance(manifest, str)
                or not isinstance(image, UploadFile)):
            raise PetError(400, "定義と画像を1つずつ送信してください。")
        return manifest, await image.read(IMAGE_LIMIT + 1)
    except (MultiPartException, ClientDisconnect, ValueError, LookupError) as exc:
        raise PetError(400, "アップロードデータが破損しています。") from exc
    finally:
        for file in parser._files_to_close_on_error:
            file.close()


def _expected_revision(request: Request) -> str | None:
    create = request.headers.getlist("if-none-match")
    match = request.headers.getlist("if-match")
    if not create and not match:
        raise PetError(428, "ペットの登録状態を確認してから操作してください。")
    if request.method == "PUT" and create == ["*"] and not match:
        return None
    if not create and len(match) == 1:
        tag = re.fullmatch(r'"([a-f0-9-]{36})"', match[0])
        if tag:
            return tag[1]
    raise PetError(400, "ペットの版指定が不正です。")


def register_web_pet_routes(app: Application, server) -> None:
    async def handle(request: Request, *, revision: str | None = None) -> Response:
        try:
            await interactive_owner(server, request, admin=False)
            if Features.is_enterprise() or Features.entertainment() is not True:
                raise PetError(403, "このプロファイルではペットを利用できません。")
            if request.method in ("PUT", "DELETE"):
                if (request.headers.getlist("x-aoitalk-pet") != ["1"]
                        or request.headers.get("sec-fetch-site") not in (None, "same-origin", "none")):
                    raise PetError(403, "別サイトからペットを変更することはできません。")
            if revision is not None:
                if len(request.query_params.getlist("revision")) > 1 or not re.fullmatch("[a-f0-9-]{36}", revision):
                    raise PetError(400, "画像の版が不正です。")
                blob = await run_in_threadpool(read_pet, revision)
                return Response(blob, media_type="image/png", headers={
                    **_HEADERS, "Content-Disposition": 'inline; filename="pet.png"',
                })
            if request.method == "PUT":
                expected = _expected_revision(request)
                manifest, sprite = await _upload(request)
                pet = await run_in_threadpool(save_pet, manifest, sprite, expected)
            elif request.method == "DELETE":
                await run_in_threadpool(delete_pet, _expected_revision(request))
                pet = None
            else:
                pet = await run_in_threadpool(read_pet)
            headers = dict(_HEADERS)
            if pet is not None:
                headers["ETag"] = f'"{pet["revision"]}"'
            return JSONResponse({"pet": pet}, headers=headers)
        except HTTPException as exc:
            raise HTTPException(exc.status_code, exc.detail, headers={**(exc.headers or {}), **_HEADERS}) from exc
        except PetError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=exc.status, headers=_HEADERS)
        except Exception:
            logging.getLogger(__name__).exception("Web pet operation failed")
            return JSONResponse({"detail": "ペットの保存領域や接続状態を確認して再試行してください。"},
                                status_code=503, headers=_HEADERS)

    @app.get("/api/pets", response_model=WebPetResponse)
    async def get_web_pet(request: Request):
        return await handle(request)

    @app.put("/api/pets", response_model=WebPetResponse)
    async def put_web_pet(request: Request):
        return await handle(request)

    @app.delete("/api/pets", response_model=WebPetResponse)
    async def delete_web_pet(request: Request):
        return await handle(request)

    @app.get("/api/pets/image", response_class=Response)
    async def web_pet_image(request: Request, revision: str = ""):
        return await handle(request, revision=revision)
