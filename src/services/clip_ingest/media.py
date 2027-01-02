"""Preview image staging (spec 4.2-4)."""
from __future__ import annotations

import io
import mimetypes
from typing import Any
from urllib.parse import urlsplit

import httpx
from starlette.datastructures import Headers, UploadFile

PREVIEW_MAX_BYTES = 10 * 1024 * 1024


class PreviewError(ValueError):
    pass


async def fetch_preview_bytes(url_service: Any, url: str) -> tuple[bytes, str]:
    """GET through UrlIngestService's SSRF guard (public hosts only, every hop checked)."""

    async with httpx.AsyncClient(
        timeout=getattr(url_service, "timeout", httpx.Timeout(15.0)),
        follow_redirects=False,
        headers=getattr(url_service, "headers", None),
    ) as client:
        response = await url_service._safe_get(client, url)
    if response.status_code != 200:
        raise PreviewError("preview fetch failed")
    mime = str(response.headers.get("content-type", "")).split(";", 1)[0].strip().lower()
    content = bytes(response.content or b"")
    if not mime.startswith("image/") or not content or len(content) > PREVIEW_MAX_BYTES:
        raise PreviewError("invalid preview image")
    return content, mime


def preview_file_name(url: str, mime: str) -> str:
    stem = (urlsplit(url).hostname or "preview").replace(":", "_")
    suffix = mimetypes.guess_extension(mime) or ".img"
    if suffix == ".jpe":
        suffix = ".jpg"
    return f"preview-{stem}{suffix}"


async def stage_preview(url_service: Any, storage: Any, user_id: Any, candidate: dict[str, Any]) -> Any:
    """Fetch the selected candidate and stage it as an ordinary upload."""

    if storage is None:
        raise PreviewError("staging unavailable")
    content, mime = await fetch_preview_bytes(url_service, str(candidate["url"]))
    upload = UploadFile(
        file=io.BytesIO(content),
        filename=preview_file_name(str(candidate["url"]), mime),
        headers=Headers({"content-type": mime}),
    )
    return await storage.stage_upload(user_id, upload)
