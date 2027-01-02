"""DB registration shared by manual and automatic Docs album uploads."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..memory.models import DocsAlbumAsset


async def get_or_create_album_asset(session, library_id, prepared):
    query = select(DocsAlbumAsset).where(
        DocsAlbumAsset.docs_library_id == library_id,
        DocsAlbumAsset.sha256 == prepared.sha256,
    )
    asset = (await session.execute(query)).scalar_one_or_none()
    if asset is not None:
        return asset
    try:
        async with session.begin_nested():
            asset = DocsAlbumAsset(docs_library_id=library_id, **vars(prepared))
            session.add(asset)
            await session.flush()
    except IntegrityError:
        asset = (await session.execute(query)).scalar_one()
    return asset
