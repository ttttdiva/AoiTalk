"""Contact image upload and node-authorized delivery."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from src.api.operations import Operations, Depends, File, Form
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select

from ...memory.models import ContactMediaAsset, ContactMediaShare, DocsLibrary, KnowledgeNode
from ...services.contact_media import MAX_BYTES, ContactMediaError, _safe_path, is_contact_node, save_contact_media, serialize_share
from ...services.docs_acl import can_read_node


class ContactMediaItem(BaseModel):
    id: UUID
    node_id: UUID
    asset_id: UUID
    original_sha256: str
    stored_sha256: str
    mime_type: str
    size_bytes: int
    width: int
    height: int
    recorded_by: UUID | None
    shared_at: datetime | None
    created_at: datetime
    source_url: str | None
    message: str | None
    note: str | None
    file_url: str


class ContactMediaList(BaseModel):
    items: list[ContactMediaItem]


def create_contact_media_router(get_db_manager, get_user_from_request, require_auth_dependency, workspace_root: Path):
    router = Operations(dependencies=[Depends(require_auth_dependency)])

    async def actor(request):
        user = await get_user_from_request(request)
        if not user or not user.get("id"):
            raise HTTPException(401, "Not authenticated")
        return UUID(str(user["id"]))

    async def readable(session, node_id, user_id):
        node = await session.get(KnowledgeNode, node_id)
        library = await session.get(DocsLibrary, node.docs_library_id) if node else None
        if not node or not library or library.library_type != "personal" or node.project_id is not None or not await can_read_node(session, node, user_id, library=library):
            raise HTTPException(404, "Node not found")
        if not await is_contact_node(session, node):
            raise HTTPException(404, "Node not found")

    @router.get("/api/docs/nodes/{node_id}/contact-media", response_model=ContactMediaList)
    async def list_media(node_id: UUID, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            await readable(session, node_id, user_id)
            rows = (await session.execute(select(ContactMediaShare, ContactMediaAsset).join(ContactMediaAsset, ContactMediaAsset.id == ContactMediaShare.asset_id).where(ContactMediaShare.node_id == node_id).order_by(ContactMediaShare.created_at.desc(), ContactMediaShare.id))).all()
            return {"items": [serialize_share(share, asset) for share, asset in rows]}
        finally:
            await session.close()

    @router.post("/api/docs/nodes/{node_id}/contact-media", response_model=ContactMediaItem)
    async def create_media(node_id: UUID, request: Request, file: UploadFile = File(...), shared_at: datetime | None = Form(None), source_url: str | None = Form(None), message: str | None = Form(None), note: str | None = Form(None), preserve_original: bool = Form(False)):
        user_id = await actor(request)
        if any(len(value or "") > limit for value, limit in ((source_url, 4096), (message, 100000), (note, 100000))):
            raise HTTPException(422, "Metadata too long")
        data = await file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "Image too large")
        if shared_at and shared_at.tzinfo:
            shared_at = shared_at.astimezone(timezone.utc).replace(tzinfo=None)
        session = await get_db_manager().get_session()
        try:
            return await save_contact_media(session, workspace_root, node_id, user_id, data, shared_at=shared_at, source_url=source_url, message=message, note=note, preserve_original=preserve_original)
        except PermissionError:
            raise HTTPException(404, "Node not found")
        except ContactMediaError as exc:
            raise HTTPException(422, str(exc))
        finally:
            await session.close()
            await file.close()

    @router.get("/api/docs/contact-media/{share_id}/file")
    async def get_media(share_id: UUID, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            share = await session.get(ContactMediaShare, share_id)
            if share is None:
                raise HTTPException(404, "Image not found")
            await readable(session, share.node_id, user_id)
            asset = await session.get(ContactMediaAsset, share.asset_id)
            try:
                path = _safe_path(Path(workspace_root), asset.file_path) if asset else None
                if path is None or not path.is_file():
                    raise ValueError()
            except (OSError, ValueError):
                raise HTTPException(404, "Image not found")
            return FileResponse(path, media_type=asset.mime_type, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
        finally:
            await session.close()

    return router
