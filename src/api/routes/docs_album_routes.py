"""Authenticated Docs albums and image delivery."""

import base64
import binascii
import json
import math
from typing import Literal
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from src.api.operations import Operations, Depends, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import Float, and_, case, cast, extract, func, or_, select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm.exc import ObjectDeletedError
from starlette.concurrency import run_in_threadpool

from ..uploads import upload_source
from ...memory.models import (
    DocsAlbumAsset,
    DocsAlbumCover,
    DocsAlbumItem,
    DocsLibrary,
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
)
from ...services.docs_acl import can_read_node, can_write_node
from ...services.docs_album_media import (
    AlbumMediaError,
    album_media_path,
    prepare_album_media,
)
from ...services.docs_album_records import get_or_create_album_asset
from ...services.upload_staging import album_upload_directory


class AlbumItem(BaseModel):
    id: UUID
    node_id: UUID
    asset_id: UUID
    album_title: str
    filename: str
    mime_type: str
    size_bytes: int
    width: int | None
    height: int | None
    captured_at: datetime | None
    utc_offset_minutes: int | None
    latitude: float | None
    longitude: float | None
    orientation: int | None
    note: str | None
    tags: list[str]
    place: str | None
    favorite: bool
    can_edit: bool
    created_at: datetime
    original_url: str
    preview_url: str
    thumbnail_url: str


class AlbumSummary(BaseModel):
    node_id: UUID
    title: str
    count: int
    cover: AlbumItem | None
    can_edit: bool
    captured_at: datetime | None
    tags: list[str]


class AlbumPage(BaseModel):
    items: list[AlbumSummary]
    next_cursor: str | None


class MediaPage(BaseModel):
    items: list[AlbumItem]
    next_cursor: str | None
    can_edit: bool
    cover_id: UUID | None


class UploadResult(BaseModel):
    item: AlbumItem
    duplicate: bool


class AlbumEdit(BaseModel):
    note: str | None = Field(None, max_length=100000)
    tags: list[str] | None = Field(None, max_length=100)
    place: str | None = Field(None, max_length=1000)
    favorite: bool | None = None
    captured_at: datetime | None = None
    utc_offset_minutes: int | None = Field(None, ge=-840, le=840)


class AlbumTagSuggestions(BaseModel):
    tags: list[str]


class CoverInput(BaseModel):
    item_id: UUID | None


def create_docs_album_router(
    get_db_manager,
    get_user_from_request,
    require_auth_dependency,
    workspace_root: Path,
    config=None,
):
    router = Operations(dependencies=[Depends(require_auth_dependency)])

    async def actor(request):
        if request.headers.get("x-forwarded-authority-source") == "web_session":
            scope = dict(request.scope)
            scope["headers"] = [
                (key, value)
                for key, value in scope.get("headers", [])
                if key.lower() != b"x-internal-auth"
                and not key.lower().startswith(b"x-forwarded-")
            ]
            request = Request(scope)
        user = await get_user_from_request(request)
        if not user or not user.get("id"):
            raise HTTPException(401, "Not authenticated")
        return UUID(str(user["id"]))

    async def eligible(session, node, user_id, write=False):
        if not node or node.archived_at is not None:
            return False
        tag = (
            await session.execute(
                select(KnowledgeSupertag.id)
                .join(
                    KnowledgeNodeSupertag,
                    KnowledgeNodeSupertag.supertag_id == KnowledgeSupertag.id,
                )
                .where(
                    KnowledgeNodeSupertag.node_id == node.id,
                    KnowledgeSupertag.docs_library_id == node.docs_library_id,
                    KnowledgeSupertag.system_key == "album",
                )
            )
        ).first()
        if not tag:
            return False
        library = await session.get(DocsLibrary, node.docs_library_id)
        return bool(
            library
            and await (can_write_node if write else can_read_node)(
                session, node, user_id, library=library
            )
        )

    async def node_access(session, node_id, user_id, write=False, lock=False):
        stmt = select(KnowledgeNode).where(KnowledgeNode.id == node_id)
        if lock:
            stmt = stmt.with_for_update()
        node = (await session.execute(stmt)).scalar_one_or_none()
        if not await eligible(session, node, user_id, write):
            raise HTTPException(404, "Album not found")
        return node

    async def item_access(session, item_id, user_id, write=False, lock=False):
        item = await session.get(DocsAlbumItem, item_id)
        if not item:
            raise HTTPException(404, "Image not found")
        node = await node_access(session, item.node_id, user_id, write, lock)
        # A concurrent removal may have happened while waiting for the node lock.
        if lock:
            try:
                await session.refresh(item)
            except (ObjectDeletedError, InvalidRequestError):
                raise HTTPException(404, "Image not found")
        asset = await session.get(DocsAlbumAsset, item.asset_id)
        if not asset or asset.docs_library_id != node.docs_library_id:
            raise HTTPException(404, "Image not found")
        return item, asset, node

    def serialize(item, asset, node, editable):
        base = f"/api/docs/album-media/{item.id}/file"
        return dict(
            id=item.id,
            node_id=node.id,
            asset_id=asset.id,
            album_title=node.title,
            filename=item.filename,
            mime_type=asset.mime_type,
            size_bytes=asset.size_bytes,
            width=asset.width,
            height=asset.height,
            captured_at=item.captured_at,
            utc_offset_minutes=item.utc_offset_minutes,
            latitude=asset.latitude,
            longitude=asset.longitude,
            orientation=asset.orientation,
            note=item.note,
            tags=item.tags or [],
            place=item.place,
            favorite=item.favorite,
            can_edit=editable,
            created_at=item.created_at,
            original_url=f"{base}/original",
            preview_url=f"{base}/preview",
            thumbnail_url=f"{base}/thumb",
        )

    async def nodes(session, user_id, supertag_id=None):
        stmt = (
            select(KnowledgeNode)
            .join(
                KnowledgeNodeSupertag, KnowledgeNodeSupertag.node_id == KnowledgeNode.id
            )
            .join(
                KnowledgeSupertag,
                KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id,
            )
            .where(
                KnowledgeSupertag.system_key == "album",
                KnowledgeSupertag.docs_library_id == KnowledgeNode.docs_library_id,
                KnowledgeNode.archived_at.is_(None),
            )
            .order_by(KnowledgeNode.id)
        )
        if supertag_id:
            stmt = stmt.where(KnowledgeSupertag.id == supertag_id)
        candidates = (await session.execute(stmt)).scalars().unique().all()
        # Only album candidates need authorization. Materializing every node
        # of a large imported Docs library causes the Photo list to time out.
        libraries = {}
        visible = []
        for node in candidates:
            library_id = node.docs_library_id
            if library_id not in libraries:
                libraries[library_id] = await session.get(DocsLibrary, library_id)
            library = libraries[library_id]
            if library is not None and await can_read_node(
                session, node, user_id, library=library
            ):
                visible.append(node)
        return visible

    def media_sort(session):
        # SQLite is used by focused tests; production PostgreSQL uses epoch.
        timestamp = func.coalesce(DocsAlbumItem.captured_at, DocsAlbumItem.created_at)
        if session.bind.dialect.name == "sqlite":
            epoch = (func.julianday(timestamp) - 2440587.5) * 86400.0
        else:
            epoch = extract("epoch", timestamp)
        return cast(
            epoch
            - case(
                (
                    DocsAlbumItem.captured_at.is_not(None),
                    func.coalesce(DocsAlbumItem.utc_offset_minutes, 0),
                ),
                else_=0,
            )
            * 60,
            Float,
        )

    def decode_cursor(cursor):
        if not cursor:
            return None
        try:
            raw = json.loads(
                base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
            )
            value, item_id = float(raw[0]), UUID(raw[1])
            if not math.isfinite(value):
                raise ValueError()
            return value, item_id
        except (
            ValueError,
            TypeError,
            IndexError,
            KeyError,
            UnicodeDecodeError,
            binascii.Error,
        ):
            raise HTTPException(422, "Invalid cursor")

    def encode_cursor(key, item_id):
        payload = json.dumps([key, str(item_id)]).encode()
        return base64.urlsafe_b64encode(payload).decode().rstrip("=")

    def decode_media_cursor(cursor, sort_by):
        if not cursor:
            return None
        if sort_by == "date_desc":
            return decode_cursor(cursor)
        try:
            raw = json.loads(
                base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
            )
            if not isinstance(raw, list) or len(raw) != 3 or raw[0] != sort_by:
                raise ValueError()
            value = raw[1] if sort_by == "name_asc" else float(raw[1])
            if (sort_by == "name_asc" and not isinstance(value, str)) or (
                sort_by != "name_asc" and not math.isfinite(value)
            ):
                raise ValueError()
            return value, UUID(raw[2])
        except (
            ValueError,
            TypeError,
            IndexError,
            KeyError,
            UnicodeDecodeError,
            binascii.Error,
        ):
            raise HTTPException(422, "Invalid cursor")

    def encode_media_cursor(sort_by, key, item_id):
        if sort_by == "date_desc":
            return encode_cursor(key, item_id)
        payload = json.dumps([sort_by, key, str(item_id)], ensure_ascii=False).encode()
        return base64.urlsafe_b64encode(payload).decode().rstrip("=")

    async def album_places(session, nodes_by_id):
        fields = KnowledgeFieldValue
        matches = await session.execute(
            select(fields.node_id, fields.value_text)
            .join(KnowledgeField, KnowledgeField.id == fields.field_id)
            .join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeField.supertag_id)
            .join(KnowledgeNode, KnowledgeNode.id == fields.node_id)
            .where(
                fields.node_id.in_(nodes_by_id),
                KnowledgeField.system_key == "album_place",
                KnowledgeSupertag.system_key == "album",
                KnowledgeField.docs_library_id == KnowledgeNode.docs_library_id,
                KnowledgeSupertag.docs_library_id == KnowledgeNode.docs_library_id,
            )
        )
        return dict(matches.all())

    async def media_page(
        session,
        node_list,
        user_id,
        q,
        tags,
        sort_by,
        date_from,
        date_to,
        place,
        favorites,
        cursor,
        limit,
    ):
        marker = decode_media_cursor(cursor, sort_by)
        if not node_list:
            return [], None
        by_id = {node.id: node for node in node_list}
        ids = list(by_id)
        # Split IN expressions to avoid oversized individual parameter lists.
        allowed = or_(
            *(
                DocsAlbumItem.node_id.in_(ids[i : i + 500])
                for i in range(0, len(ids), 500)
            )
        )
        sort = (
            func.lower(DocsAlbumItem.filename)
            if sort_by == "name_asc"
            else media_sort(session)
        )
        ascending = sort_by in ("date_asc", "name_asc")
        statement = (
            select(DocsAlbumItem, DocsAlbumAsset, sort.label("sort_value"))
            .join(DocsAlbumAsset, DocsAlbumAsset.id == DocsAlbumItem.asset_id)
            .join(KnowledgeNode, KnowledgeNode.id == DocsAlbumItem.node_id)
            .where(
                allowed, DocsAlbumAsset.docs_library_id == KnowledgeNode.docs_library_id
            )
        )
        if favorites:
            statement = statement.where(DocsAlbumItem.favorite.is_(True))
        if date_from:
            statement = statement.where(
                DocsAlbumItem.captured_at
                >= datetime.combine(date_from, datetime.min.time())
            )
        if date_to and date_to != date.max:
            statement = statement.where(
                DocsAlbumItem.captured_at
                < datetime.combine(date_to + timedelta(days=1), datetime.min.time())
            )
        places = await album_places(session, by_id) if q or place else {}
        query_text = q.casefold() if q else ""
        tag_texts = {tag.casefold() for tag in tags if tag}
        place_text = place.casefold() if place else ""
        # Text and tags are checked on batches in Python for Unicode casefold
        # and exact JSON tag matching (consistent on PostgreSQL and SQLite).
        matched = []
        while len(matched) <= limit:
            query = statement
            if marker:
                query = query.where(
                    or_(
                        sort > marker[0] if ascending else sort < marker[0],
                        and_(
                            sort == marker[0],
                            DocsAlbumItem.id > marker[1]
                            if ascending
                            else DocsAlbumItem.id < marker[1],
                        ),
                    )
                )
            rows = (
                await session.execute(
                    query.order_by(
                        sort.asc() if ascending else sort.desc(),
                        DocsAlbumItem.id.asc()
                        if ascending
                        else DocsAlbumItem.id.desc(),
                    ).limit(200)
                )
            ).all()
            if not rows:
                break
            for item, asset, value in rows:
                node = by_id[item.node_id]
                location = " ".join(filter(None, (item.place, places.get(node.id))))
                if (
                    query_text
                    and query_text
                    not in " ".join(
                        [
                            item.filename,
                            item.note or "",
                            location,
                            node.title,
                            *(item.tags or []),
                        ]
                    ).casefold()
                ):
                    continue
                if not tag_texts.issubset(
                    {str(t).casefold() for t in (item.tags or [])}
                ):
                    continue
                if place_text and place_text not in location.casefold():
                    continue
                matched.append((item, asset, node, value))
                if len(matched) > limit:
                    break
            if len(matched) > limit or len(rows) < 200:
                break
            marker = (rows[-1][2], rows[-1][0].id)
        page = matched[:limit]
        edit = {}
        output = []
        for item, asset, node, value in page:
            if node.id not in edit:
                edit[node.id] = await eligible(session, node, user_id, True)
            output.append(serialize(item, asset, node, edit[node.id]))
        next_cursor = (
            encode_media_cursor(sort_by, page[-1][3], page[-1][0].id)
            if len(matched) > limit
            else None
        )
        return output, next_cursor

    @router.get(
        "/api/docs/albums", response_model=AlbumPage, operation_id="docs_albums_list"
    )
    async def list_albums(
        request: Request,
        supertag_id: UUID | None = None,
        q: str | None = Query(None, max_length=200),
        tags: list[str] = Query(default=[]),
        sort: Literal["date_desc", "date_asc", "name_asc"] = "date_desc",
        cursor: str | None = Query(None, max_length=32768),
        limit: int = Query(50, ge=1, le=100),
    ):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            visible = await nodes(session, user_id, supertag_id)
            if q:
                visible = [n for n in visible if q.casefold() in n.title.casefold()]
            by_id = {node.id: node for node in visible}
            summaries = {
                node.id: dict(
                    node_id=node.id,
                    title=node.title,
                    count=0,
                    captured_at=None,
                    tags=set(),
                    _sort_date=None,
                    _newest_id=None,
                )
                for node in visible
            }
            ids = list(by_id)
            if ids:
                allowed = or_(
                    *(
                        DocsAlbumItem.node_id.in_(ids[i : i + 500])
                        for i in range(0, len(ids), 500)
                    )
                )
                statement = (
                    select(
                        DocsAlbumItem.node_id,
                        DocsAlbumItem.id,
                        DocsAlbumItem.captured_at,
                        DocsAlbumItem.tags,
                        media_sort(session).label("sort_value"),
                    )
                    .join(DocsAlbumAsset, DocsAlbumAsset.id == DocsAlbumItem.asset_id)
                    .join(KnowledgeNode, KnowledgeNode.id == DocsAlbumItem.node_id)
                    .where(
                        allowed,
                        DocsAlbumAsset.docs_library_id == KnowledgeNode.docs_library_id,
                    )
                    .execution_options(yield_per=500)
                )
                rows = await session.stream(statement)
                async for node_id, item_id, captured_at, item_tags, value in rows:
                    summary = summaries[node_id]
                    summary["count"] += 1
                    summary["tags"].update(item_tags or [])
                    if summary["_sort_date"] is None or (float(value), item_id.int) > (
                        summary["_sort_date"],
                        summary["_newest_id"].int,
                    ):
                        summary["captured_at"] = captured_at
                        summary["_sort_date"] = float(value)
                        summary["_newest_id"] = item_id
            tag_texts = {tag.casefold() for tag in tags if tag}
            result = [
                summary
                for summary in summaries.values()
                if tag_texts.issubset({tag.casefold() for tag in summary["tags"]})
            ]

            def album_key(item):
                if sort == "name_asc":
                    return (item["title"].casefold(), str(item["node_id"]))
                value = item["_sort_date"]
                return (
                    value is None,
                    -(value or 0) if sort == "date_desc" else (value or 0),
                    str(item["node_id"]),
                )

            result.sort(key=album_key)
            legacy = False
            if cursor:
                try:
                    legacy_id = UUID(cursor)
                except ValueError:
                    try:
                        raw = json.loads(
                            base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
                        )
                        if (
                            not isinstance(raw, list)
                            or len(raw) != 2
                            or raw[0] != sort
                            or not isinstance(raw[1], list)
                        ):
                            raise ValueError()
                        marker = tuple(raw[1])
                        if len(marker) != (2 if sort == "name_asc" else 3):
                            raise ValueError()
                        result = [item for item in result if album_key(item) > marker]
                    except (
                        ValueError,
                        TypeError,
                        StopIteration,
                        UnicodeDecodeError,
                        binascii.Error,
                    ):
                        raise HTTPException(422, "Invalid cursor")
                else:
                    legacy = True
                    result = [
                        item for item in result if item["node_id"].int > legacy_id.int
                    ]
                    result.sort(key=lambda item: item["node_id"].int)
            page = result[:limit]
            next_cursor = None
            if len(result) > limit:
                if legacy:
                    next_cursor = str(page[-1]["node_id"])
                else:
                    payload = json.dumps(
                        [sort, album_key(page[-1])], ensure_ascii=False
                    ).encode()
                    next_cursor = base64.urlsafe_b64encode(payload).decode().rstrip("=")
            for item in page:
                node = by_id[item["node_id"]]
                editable = await eligible(session, node, user_id, True)
                cover = await session.get(DocsAlbumCover, node.id)
                selected = None
                for candidate in (cover.item_id if cover else None, item["_newest_id"]):
                    if candidate is None:
                        continue
                    selected = (
                        await session.execute(
                            select(DocsAlbumItem, DocsAlbumAsset)
                            .join(
                                DocsAlbumAsset,
                                DocsAlbumAsset.id == DocsAlbumItem.asset_id,
                            )
                            .where(
                                DocsAlbumItem.id == candidate,
                                DocsAlbumItem.node_id == node.id,
                                DocsAlbumAsset.docs_library_id == node.docs_library_id,
                            )
                        )
                    ).first()
                    if selected:
                        break
                item["cover"] = (
                    serialize(selected[0], selected[1], node, editable)
                    if selected
                    else None
                )
                item["can_edit"] = editable
                item["tags"] = sorted(
                    item["tags"], key=lambda tag: (tag.casefold(), tag)
                )
                item.pop("_sort_date")
                item.pop("_newest_id")
            return dict(items=page, next_cursor=next_cursor)
        finally:
            await session.close()

    async def media_listing(
        request,
        node_id,
        supertag_id,
        q,
        tags,
        sort_by,
        date_from,
        date_to,
        place,
        favorites,
        cursor,
        limit,
    ):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            visible = (
                [await node_access(session, node_id, user_id)]
                if node_id
                else await nodes(session, user_id, supertag_id)
            )
            page, next_cursor = await media_page(
                session,
                visible,
                user_id,
                q,
                tags,
                sort_by,
                date_from,
                date_to,
                place,
                favorites,
                cursor,
                limit,
            )
            cover = await session.get(DocsAlbumCover, node_id) if node_id else None
            return dict(
                items=page,
                next_cursor=next_cursor,
                can_edit=bool(
                    node_id and await eligible(session, visible[0], user_id, True)
                ),
                cover_id=cover.item_id if cover else None,
            )
        finally:
            await session.close()

    @router.get(
        "/api/docs/album-media",
        response_model=MediaPage,
        operation_id="docs_album_media_all",
    )
    async def all_media(
        request: Request,
        supertag_id: UUID | None = None,
        q: str | None = Query(None, max_length=200),
        tag: str | None = Query(None, max_length=200),
        tags: list[str] = Query(default=[]),
        sort: Literal["date_desc", "date_asc", "name_asc"] = "date_desc",
        date_from: date | None = None,
        date_to: date | None = None,
        place: str | None = Query(None, max_length=1000),
        favorites: bool = False,
        cursor: str | None = Query(None, max_length=32768),
        limit: int = Query(50, ge=1, le=100),
    ):
        return await media_listing(
            request,
            None,
            supertag_id,
            q,
            [*tags, *([tag] if tag else [])],
            sort,
            date_from,
            date_to,
            place,
            favorites,
            cursor,
            limit,
        )

    @router.get(
        "/api/docs/album-media/tags",
        response_model=AlbumTagSuggestions,
        operation_id="docs_album_media_tags",
    )
    async def list_tags(
        request: Request, node_id: UUID | None = None, supertag_id: UUID | None = None
    ):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            if node_id and not supertag_id:
                visible = [await node_access(session, node_id, user_id)]
            else:
                visible = await nodes(session, user_id, supertag_id)
                if node_id:
                    await node_access(session, node_id, user_id)
                    visible = [node for node in visible if node.id == node_id]
            if not visible:
                return {"tags": []}
            ids = [node.id for node in visible]
            allowed = or_(
                *(
                    DocsAlbumItem.node_id.in_(ids[i : i + 500])
                    for i in range(0, len(ids), 500)
                )
            )
            statement = (
                select(DocsAlbumItem.tags)
                .join(DocsAlbumAsset, DocsAlbumAsset.id == DocsAlbumItem.asset_id)
                .join(KnowledgeNode, KnowledgeNode.id == DocsAlbumItem.node_id)
                .where(
                    allowed,
                    DocsAlbumAsset.docs_library_id == KnowledgeNode.docs_library_id,
                )
                .execution_options(yield_per=500)
            )
            result = set()
            rows = await session.stream(statement)
            async for (item_tags,) in rows:
                result.update(item_tags or [])
            return {"tags": sorted(result, key=lambda tag: (tag.casefold(), tag))}
        finally:
            await session.close()

    @router.get(
        "/api/docs/nodes/{node_id}/album-media",
        response_model=MediaPage,
        operation_id="docs_album_media_list",
    )
    async def list_media(
        node_id: UUID,
        request: Request,
        q: str | None = Query(None, max_length=200),
        tag: str | None = Query(None, max_length=200),
        tags: list[str] = Query(default=[]),
        sort: Literal["date_desc", "date_asc", "name_asc"] = "date_desc",
        date_from: date | None = None,
        date_to: date | None = None,
        place: str | None = Query(None, max_length=1000),
        favorites: bool = False,
        cursor: str | None = Query(None, max_length=32768),
        limit: int = Query(50, ge=1, le=100),
    ):
        return await media_listing(
            request,
            node_id,
            None,
            q,
            [*tags, *([tag] if tag else [])],
            sort,
            date_from,
            date_to,
            place,
            favorites,
            cursor,
            limit,
        )

    @router.post(
        "/api/docs/nodes/{node_id}/album-media",
        response_model=UploadResult,
        operation_id="docs_album_media_upload",
    )
    async def upload(node_id: UUID, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            node = await node_access(session, node_id, user_id, True, True)
            try:
                async with upload_source(
                    request, user_id, directory=album_upload_directory(workspace_root)
                ) as source:
                    prepared = await run_in_threadpool(
                        prepare_album_media,
                        Path(workspace_root),
                        node.docs_library_id,
                        source.path,
                    )
            except AlbumMediaError as exc:
                raise HTTPException(422, str(exc))
            asset = await get_or_create_album_asset(
                session, node.docs_library_id, prepared
            )
            item = (
                await session.execute(
                    select(DocsAlbumItem).where(
                        DocsAlbumItem.node_id == node.id,
                        DocsAlbumItem.asset_id == asset.id,
                    )
                )
            ).scalar_one_or_none()
            duplicate = item is not None
            if not item:
                filename = (source.name or "image").replace("\x00", "").replace(
                    "\\", "/"
                ).split("/")[-1][:255] or "image"
                item = DocsAlbumItem(
                    node_id=node.id,
                    asset_id=asset.id,
                    filename=filename,
                    captured_at=asset.captured_at,
                    utc_offset_minutes=asset.utc_offset_minutes,
                    tags=[],
                    favorite=False,
                )
                session.add(item)
                await session.flush()
            result = serialize(item, asset, node, True)
            await session.commit()
            return dict(item=result, duplicate=duplicate)
        finally:
            await session.close()

    @router.patch(
        "/api/docs/album-media/{item_id}",
        response_model=AlbumItem,
        operation_id="docs_album_media_edit",
    )
    async def edit(item_id: UUID, body: AlbumEdit, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            item, asset, node = await item_access(session, item_id, user_id, True, True)
            for key, value in body.model_dump(exclude_unset=True).items():
                if key in ("tags", "favorite") and value is None:
                    raise HTTPException(422, f"{key} cannot be null")
                if key == "tags" and any(len(tag) > 200 for tag in value):
                    raise HTTPException(422, "Tag too long")
                if (
                    key == "captured_at"
                    and value is not None
                    and value.tzinfo is not None
                ):
                    raise HTTPException(
                        422, "captured_at must be local without timezone"
                    )
                setattr(item, key, value)
            result = serialize(item, asset, node, True)
            await session.commit()
            return result
        finally:
            await session.close()

    @router.put(
        "/api/docs/nodes/{node_id}/album-cover",
        response_model=CoverInput,
        operation_id="docs_album_cover_set",
    )
    async def set_cover(node_id: UUID, body: CoverInput, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            await node_access(session, node_id, user_id, True, True)
            cover = await session.get(DocsAlbumCover, node_id)
            if body.item_id is None:
                if cover:
                    await session.delete(cover)
            else:
                item = await session.get(DocsAlbumItem, body.item_id)
                if not item or item.node_id != node_id:
                    raise HTTPException(404, "Image not found")
                if cover:
                    cover.item_id = item.id
                else:
                    session.add(DocsAlbumCover(node_id=node_id, item_id=item.id))
            await session.commit()
            return body
        finally:
            await session.close()

    @router.delete(
        "/api/docs/album-media/{item_id}",
        status_code=204,
        operation_id="docs_album_media_remove",
    )
    async def remove(item_id: UUID, request: Request):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            item, _, _ = await item_access(session, item_id, user_id, True, True)
            cover = await session.get(DocsAlbumCover, item.node_id)
            if cover and cover.item_id == item.id:
                await session.delete(cover)
            await session.delete(item)
            await session.commit()
            return Response(status_code=204)
        finally:
            await session.close()

    @router.post(
        "/api/docs/album-media/{item_id}/suggest-tags",
        response_model=AlbumTagSuggestions,
        operation_id="docs_album_media_suggest_tags",
    )
    async def suggest_tags(item_id: UUID, request: Request):
        from ...services.docs_album_vision import (
            AlbumVisionError,
            AlbumVisionUnavailable,
            suggest_album_tags,
        )

        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            _, asset, node = await item_access(session, item_id, user_id, True)
            if not asset.mime_type.startswith("image/"):
                raise HTTPException(422, "AIタグ候補は写真に対応しています。")
            project_id = node.project_id
            try:
                path = album_media_path(
                    Path(workspace_root), asset.docs_library_id, asset.sha256, "thumb"
                )
                if not path.is_file():
                    raise AlbumMediaError("Missing image")
            except AlbumMediaError:
                raise HTTPException(404, "Image not found")
        finally:
            await session.close()
        try:
            tags = await suggest_album_tags(
                config, path, user_id=user_id, project_id=project_id
            )
        except AlbumVisionUnavailable as exc:
            raise HTTPException(409, str(exc))
        except AlbumVisionError as exc:
            raise HTTPException(502, str(exc))
        return {"tags": tags}

    @router.get(
        "/api/docs/album-media/{item_id}/file/{variant}",
        operation_id="docs_album_media_file",
        response_class=FileResponse,
        responses={
            200: {
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                }
            }
        },
    )
    async def get_file(
        item_id: UUID,
        variant: Literal["original", "preview", "thumb"],
        request: Request,
    ):
        user_id = await actor(request)
        session = await get_db_manager().get_session()
        try:
            item, asset, _ = await item_access(session, item_id, user_id)
            uses_original = variant == "original" or (
                variant == "preview" and asset.mime_type == "video/mp4"
            )
            try:
                path = album_media_path(
                    Path(workspace_root),
                    asset.docs_library_id,
                    asset.sha256,
                    "original" if uses_original else variant,
                )
                if not path.is_file():
                    raise AlbumMediaError("Missing image")
            except AlbumMediaError:
                raise HTTPException(404, "Image not found")
            return FileResponse(
                path,
                media_type=asset.mime_type if uses_original else "image/jpeg",
                filename=item.filename if variant == "original" else None,
                headers={
                    "Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        finally:
            await session.close()

    return router
