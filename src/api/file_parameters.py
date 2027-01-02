"""URL-free Files arguments and opaque, per-user browser media handles."""

import re
import secrets
import time
from collections import OrderedDict
from threading import Lock

from pydantic import BaseModel, Field
from starlette.datastructures import QueryParams
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from .operations import Application, Depends

_FILES = re.compile(
    r"/api/(?:migemo|(?:explorer|filer)/.+|projects/[^/]+/files(?:/.*)?"
    r"|storage/roots/[^/]+/.+|remote-servers/[^/]+/workspace/.+"
    r"|spaces/[^/]+/explorer/(?:bookmarks|launchers))"
)
_MEDIA = re.compile(
    r"/api/(?:explorer/(?:serve|download|video-thumbnail|image-thumbnail)"
    r"|filer/(?:file|video-thumbnail|image-thumbnail)"
    r"|projects/[^/]+/files/download|storage/roots/[^/]+/download"
    r"|remote-servers/[^/]+/workspace/download)"
)
_TTL = 2 * 60 * 60
_CAPACITY = 8192


class MediaTarget(BaseModel):
    endpoint: str = Field(max_length=1024)
    params: str = Field(min_length=1, max_length=65536)


def register_file_parameters(app: Application, server, require_auth) -> None:
    # FileResponse must stay on its original route for Range, HEAD, cleanup
    # and authorization. A handle only supplies arguments to that route.
    tickets: OrderedDict[str, tuple[float, str, str, str]] = OrderedDict()
    lock = Lock()

    async def owner(request: Request) -> str:
        if getattr(server, "auth_enabled", None) is False:
            return "default_user"
        info = await server._get_user_info_from_request(request)
        if not info or not info.get("id"):
            raise HTTPException(401, "Not authenticated")
        return str(info["id"])

    @app.post("/api/explorer/media-ticket", include_in_schema=False)
    async def media_ticket(
        payload: MediaTarget, request: Request, _: None = Depends(require_auth)
    ):
        if not _MEDIA.fullmatch(payload.endpoint) or not QueryParams(payload.params).get("path"):
            raise HTTPException(400, "Invalid media target")
        principal = await owner(request)
        token = secrets.token_urlsafe(32)
        with lock:
            now = time.monotonic()
            while tickets and (
                len(tickets) >= _CAPACITY or next(iter(tickets.values()))[0] <= now
            ):
                tickets.popitem(last=False)
            tickets[token] = (now + _TTL, principal, payload.endpoint, payload.params)
        return JSONResponse({"ticket": token}, headers={"Cache-Control": "private, no-store"})

    async def resolve(request: Request) -> QueryParams | None:
        path = request.scope["path"]
        if not _FILES.fullmatch(path):
            return None
        args = request.headers.getlist("x-aoitalk-files")
        if args:
            if len(args) != 1 or request.scope["query_string"]:
                raise HTTPException(400, "Ambiguous file parameters")
            return QueryParams(args[0])
        if not _MEDIA.fullmatch(path) or "ticket" not in request.query_params:
            return None
        items = request.query_params.multi_items()
        if (
            request.method not in ("GET", "HEAD")
            or {key for key, _ in items} - {"ticket", "prepare_only"}
            or len(items) != len({key for key, _ in items})
            or request.query_params.get("prepare_only") not in (None, "true", "false")
        ):
            raise HTTPException(400, "Invalid media request")
        token = request.query_params["ticket"]
        principal = await owner(request)
        with lock:
            item = tickets.get(token)
            now = time.monotonic()
            if not item or item[0] <= now or item[1:3] != (principal, path):
                raise HTTPException(404, "Media ticket unavailable")
            tickets[token] = (now + _TTL, principal, path, item[3])
            tickets.move_to_end(token)
        params = QueryParams(item[3])
        if "prepare_only" in request.query_params:
            params = QueryParams(
                [*params.multi_items(),
                 ("prepare_only", request.query_params["prepare_only"])]
            )
        return params

    app.resolve_operation_params = resolve
