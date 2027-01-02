"""統合キャラクター管理ルート。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Optional

from src.api.operations import Operations, Depends, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from ..character_avatars import (
    PRIVATE_AVATAR_HEADERS, attach_character_avatars, attach_character_picker_data, attach_character_portraits,
)

from ...shared_characters import SharedCharactersError, SharedCharacterService
from ...shared_characters.contract import verify_adopted_payload
from ...services.character_shared_link_service import apply_revision, unlink, link_status, create_profile, is_managed_by_other_user
from .shared_characters_routes import _default_store_factory

from ...services.character_card_service import (
    export_as_png,
    export_character_card_v2,
    import_character_card_v2,
)
from ...services.character_service import (
    CharacterError,
    CharacterNotFoundError,
    create_character,
    delete_character,
    get_character,
    list_characters,
    update_character,
)
from .schemas import CreateCharacterRequest, UpdateCharacterRequest

logger = logging.getLogger(__name__)


class CharacterRevisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision_id: str


class CharacterReorderBody(BaseModel):
    characterIds: Any = None


class CharacterCreateSharedProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tone: Optional[str] = Field(default=None, max_length=1000)
    shared_id: Optional[str] = None
    expected_revision: Optional[int] = Field(default=None, ge=0)
    operation_key: Optional[str] = None
    kind: Literal["general", "u1"] = "general"
    base_shared_id: Optional[str] = None
    management_name: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = Field(default=None, max_length=4000)
    personality_summary: Optional[str] = Field(default=None, max_length=1000)
    example_messages: Optional[str] = Field(default=None, max_length=4000)
    appearance: Optional[str] = Field(default=None, max_length=2000)
    aliases: Optional[list[str]] = None


def build_characters_router(require_auth: Callable[..., Any], app_instance: Any = None, *, store_factory=None) -> Operations:
    """統合キャラクター管理の APIRouter を構築する。"""

    characters_router = Operations(
        prefix="/api/characters/manage",
        tags=["characters"],
    )

    async def owner_id(request: Request) -> str:
        if app_instance is None:
            raise HTTPException(status_code=503, detail="認証サービスが利用できません")
        try:
            user = await app_instance._get_user_info_from_request(request, raise_on_db_error=True)
        except Exception as exc:
            raise HTTPException(status_code=503, detail="認証DBに到達できません") from exc
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="Unauthorized")
        return str(user["id"])

    def factory():
        return store_factory or _default_store_factory(app_instance)

    def basic_link(char: dict, managed_by_other_user: Optional[bool] = None) -> dict:
        """正本へ問い合わせずに、行に保存済みの値だけで作るリンク状態。"""
        snapshot = char.get("shared_profile_snapshot") or {}
        return {"shared_id": char["shared_character_id"], "revision": snapshot.get("revision"), "checksum": char.get("shared_canonical_checksum"), "has_update": None, "withdrawn": None, "managed_by_other_user": managed_by_other_user}

    async def enrich(char: dict, request: Request) -> dict:
        if not char.get("shared_character_id"):
            char["shared_link"] = None
            return char
        char["shared_link"] = basic_link(char)
        try:
            owner = await owner_id(request)
            if is_managed_by_other_user(char.get("shared_profile_snapshot"), owner):
                # 別ユーザーが管理するリンクは、保存済みの適用版を読み取り専用で扱う。
                char["shared_link"] = basic_link(char, True)
            else:
                char["shared_link"] = basic_link(char, False)
                char["shared_link"] = await link_status(char, owner, factory())
        except Exception:
            # The applied snapshot is usable even while the canonical store is unavailable.
            logger.warning("共有キャラクター更新状態を取得できません", exc_info=True)
        return char

    async def execute(call):
        try:
            return await call
        except (CharacterError, SharedCharactersError) as exc:
            raise HTTPException(status_code=exc.status_code if isinstance(exc, CharacterError) else exc.http_status, detail=exc.message) from exc

    @characters_router.post("/{character_id}/shared-link")
    async def link_character(character_id: str, body: CharacterRevisionBody, request: Request):
        owner = await owner_id(request)
        char = await execute(apply_revision(character_id, owner, factory(), body.revision_id))
        return {"success": True, "character": await enrich(char, request)}

    @characters_router.delete("/{character_id}/shared-link")
    async def unlink_character(character_id: str, request: Request):
        owner = await owner_id(request)
        return {"success": True, "character": await execute(unlink(character_id, owner))}

    @characters_router.post("/{character_id}/shared-link/apply")
    async def apply_character_revision(character_id: str, body: CharacterRevisionBody, request: Request):
        owner = await owner_id(request)
        char = await execute(apply_revision(character_id, owner, factory(), body.revision_id, require_link=True))
        return {"success": True, "character": await enrich(char, request)}

    @characters_router.get("/{character_id}/shared-link/check-update")
    async def check_character_update(character_id: str, request: Request):
        owner = await owner_id(request)
        char = await execute(get_character(character_id))
        return {"success": True, "shared_link": await execute(link_status(char, owner, factory(), differences=True))}

    @characters_router.post("/{character_id}/shared-profile")
    async def create_character_profile(character_id: str, body: CharacterCreateSharedProfileBody, request: Request):
        owner = await owner_id(request)
        revision = await execute(create_profile(character_id, owner, factory(), body))
        return {"success": True, "revision": revision}

    @characters_router.get("")
    async def list_characters_endpoint(
        request: Request,
        type: Optional[str] = Query(None),
        enabled_only: bool = Query(False),
        _=Depends(require_auth),
    ):
        """キャラクター一覧を取得"""
        try:
            chars = await list_characters(type_filter=type, enabled_only=enabled_only)
            linked = [c for c in chars if c.get("shared_character_id")]
            for char in chars:
                char["shared_link"] = basic_link(char) if char.get("shared_character_id") else None
            if linked:
                try:
                    owner = await owner_id(request)
                except Exception:
                    logger.warning("共有キャラクター更新状態を取得できません", exc_info=True)
                    owner = None
                owned = []
                for char in linked if owner else []:
                    managed = is_managed_by_other_user(char.get("shared_profile_snapshot"), owner)
                    char["shared_link"]["managed_by_other_user"] = managed
                    if not managed:
                        owned.append(char)
                if owned:
                    try:
                        items = await asyncio.to_thread(lambda: SharedCharacterService(factory()(owner)).list_shared(include_withdrawn=True))
                        by_id = {item["shared_id"]: item for item in items}
                        for char in owned:
                            snapshot = char.get("shared_profile_snapshot") or {}
                            try:
                                verify_adopted_payload(snapshot["profile"], snapshot["revision"], char["shared_canonical_checksum"])
                                if snapshot["profile"]["shared_id"] != char["shared_character_id"]:
                                    continue
                                item = by_id.get(char["shared_character_id"])
                                if item is None:
                                    continue
                                withdrawn = item["withdrawn"]
                                revision = snapshot["revision"]
                                char["shared_link"] = {"shared_id": item["shared_id"], "adopted_revision": revision, "revision": revision, "checksum": char["shared_canonical_checksum"], "head_revision": None if withdrawn else item["revision"], "head_revision_id": None if withdrawn else item["head_revision_id"], "has_update": False if withdrawn else item["revision"] > revision, "withdrawn": withdrawn, "managed_by_other_user": False}
                            except (KeyError, TypeError, SharedCharactersError):
                                logger.warning("共有キャラクター snapshot を検証できません", exc_info=True)
                    except Exception:
                        logger.warning("共有キャラクター更新状態を取得できません", exc_info=True)
            chars = await _owner_order(request, chars)
            chars = await attach_character_picker_data(app_instance, request, chars)
            chars = await attach_character_portraits(app_instance, request, chars)
            return JSONResponse(
                content={"success": True, "characters": chars},
                headers=PRIVATE_AVATAR_HEADERS,
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error("キャラクター一覧取得エラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    async def _owner_order(request: Request, chars: list) -> list:
        """Vellium characters.ts ORDER BY sort_order: the caller's manual order, new ones first."""
        from ...services.character_engine.chats import ordered

        try:
            owner = await owner_id(request)
        except HTTPException:
            return chars
        try:
            return await ordered(owner, chars)
        except Exception:
            # The order is a presentation preference; the list itself stays available.
            logger.warning("キャラクターの並び順を取得できません", exc_info=True)
            return chars

    @characters_router.patch("/reorder")
    async def reorder_characters_endpoint(
        body: CharacterReorderBody,
        request: Request,
        _=Depends(require_auth),
    ):
        """PATCH /api/characters/reorder: every character exactly once, saved for the caller."""
        from ...services.character_engine.chats import reorder
        from ...services.character_engine.store import EngineError

        owner = await owner_id(request)
        try:
            chars = await reorder(owner, body.characterIds, await list_characters())
        except EngineError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        return JSONResponse(content={"success": True, "characters": chars}, headers=PRIVATE_AVATAR_HEADERS)

    @characters_router.get("/{character_id}")
    async def get_character_endpoint(
        character_id: str,
        request: Request,
        _=Depends(require_auth),
    ):
        """キャラクター詳細を取得（IDまたはslug）"""
        try:
            char = await enrich(await get_character(character_id), request)
            char = (await attach_character_avatars(app_instance, request, [char]))[0]
            char = (await attach_character_portraits(app_instance, request, [char]))[0]
            return JSONResponse(
                content={"success": True, "character": char},
                headers=PRIVATE_AVATAR_HEADERS,
            )
        except CharacterNotFoundError as e:
            raise HTTPException(status_code=404, detail=e.message)
        except HTTPException:
            raise
        except Exception as e:
            logger.error("キャラクター取得エラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    @characters_router.post("")
    async def create_character_endpoint(
        req: CreateCharacterRequest,
        request: Request,
        _=Depends(require_auth),
    ):
        """キャラクターを作成"""
        try:
            char = await create_character(req.model_dump())
            return JSONResponse(
                content={"success": True, "character": char},
                status_code=201,
            )
        except CharacterError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message)
        except Exception as e:
            logger.error("キャラクター作成エラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    @characters_router.put("/{character_id}")
    async def update_character_endpoint(
        character_id: str,
        req: UpdateCharacterRequest,
        request: Request,
        _=Depends(require_auth),
    ):
        """キャラクターを更新"""
        try:
            data = {k: v for k, v in req.model_dump().items() if v is not None}
            char = await update_character(character_id, data)
            return JSONResponse(content={"success": True, "character": char})
        except CharacterNotFoundError as e:
            raise HTTPException(status_code=404, detail=e.message)
        except CharacterError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message)
        except Exception as e:
            logger.error("キャラクター更新エラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    @characters_router.delete("/{character_id}")
    async def delete_character_endpoint(
        character_id: str,
        request: Request,
        _=Depends(require_auth),
    ):
        """キャラクターを削除"""
        try:
            await delete_character(character_id)
            return JSONResponse(
                content={"success": True, "message": "キャラクターを削除しました"}
            )
        except CharacterNotFoundError as e:
            raise HTTPException(status_code=404, detail=e.message)
        except Exception as e:
            logger.error("キャラクター削除エラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    @characters_router.post("/{character_id}/toggle")
    async def toggle_character_endpoint(
        character_id: str,
        request: Request,
        _=Depends(require_auth),
    ):
        """キャラクターの有効/無効を切り替え"""
        try:
            current = await get_character(character_id)
            new_state = not current.get("is_enabled", True)
            updated = await update_character(character_id, {"is_enabled": new_state})
            return JSONResponse(content={"success": True, "character": updated})
        except CharacterNotFoundError as e:
            raise HTTPException(status_code=404, detail=e.message)
        except Exception as e:
            logger.error("キャラクタートグルエラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    # ── Character Card V2 エクスポート / インポート ──

    @characters_router.get("/{character_id}/export")
    async def export_character_card_v2_endpoint(
        character_id: str,
        request: Request,
        _=Depends(require_auth),
    ):
        """キャラクターを Character Card V2 JSON としてエクスポート"""
        owner = await owner_id(request)
        try:
            v2_data = await export_character_card_v2(character_id, owner)
            return JSONResponse(content={"success": True, "card": v2_data})
        except CharacterNotFoundError as e:
            raise HTTPException(status_code=404, detail=e.message)
        except Exception as e:
            logger.error("CC V2 エクスポートエラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    @characters_router.get("/{character_id}/export-png")
    async def export_character_card_v2_png_endpoint(
        character_id: str,
        request: Request,
        _=Depends(require_auth),
    ):
        """キャラクターを Character Card V2 PNG としてエクスポート"""
        owner = await owner_id(request)
        try:
            char = await get_character(character_id)
            png_bytes = await export_as_png(character_id, owner)
            filename = f"{char.get('slug', 'character')}.png"
            return Response(
                content=png_bytes,
                media_type="image/png",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                },
            )
        except CharacterNotFoundError as e:
            raise HTTPException(status_code=404, detail=e.message)
        except Exception as e:
            logger.error("CC V2 PNGエクスポートエラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    @characters_router.post("/import")
    async def import_character_card_v2_endpoint(
        request: Request,
        _=Depends(require_auth),
    ):
        """Character Card V2 をインポート（JSON body または PNG UploadFile）

        character_book は取込んだ利用者の LoreBook になる。
        """
        owner = await owner_id(request)
        try:
            content_type = request.headers.get("content-type", "")

            if "multipart/form-data" in content_type:
                # ファイルアップロード（PNG）
                form = await request.form()
                file = form.get("file")
                if not file:
                    raise HTTPException(
                        status_code=400, detail="ファイルが指定されていません"
                    )
                file_bytes = await file.read()
                char = await import_character_card_v2(file_bytes, owner)
            else:
                # JSON body
                body = await request.json()
                char = await import_character_card_v2(body, owner)

            return JSONResponse(
                content={"success": True, "character": char},
                status_code=201,
            )
        except CharacterError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            logger.error("CC V2 インポートエラー: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    return characters_router
