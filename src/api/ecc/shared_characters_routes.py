"""41正本の共有キャラクターAPIルーター（Task37a47045）。

新規prefix ``/api/shared-characters``。既存の ``characters_routes``
（``/api/characters/manage``）とは別prefix・別責務で、共有正本の
登録・一覧・head／過去版読出し・更新比較・撤回と、認証主体の
自己確認（context）だけを扱う。

認証（設計の要点。追補 1794196107／確定チェックリスト 1794197986）:
- 唯一の認証境界は ``app_instance._get_user_info_from_request(request,
  raise_on_db_error=True)`` による厳格主体解決である。既存の cookie 強制
  （``require_auth``／``_enforce_cookie_auth``／``_is_request_authenticated``）
  はこの router の endpoint に ``Depends`` として付けない。旧 guard は
  長期token／JWT／cookie の DB 障害を ``raise_on_db_error=False`` で
  None／False にして先に 401 へ変換するため、厳格 resolver が 0 回の
  まま DB 障害が 401 化けする。``build_shared_characters_router`` の
  ``require_auth`` 引数は配線互換のために受け取るだけで、認証境界としては
  使わない（既存 auth 関数は編集しない）。
- 未解決は 401、認証DB障害は 503。``auth_enabled=False`` でも主体が
  確定できなければ 401 で fail closed し、暗黙の default owner を作らない。
- 無効Bearer＋有効cookie同送は Bearer 優先で拒否する（既存の
  ``_get_user_info_from_request`` の順序どおり。cookie へのフォールバックなし）。
- ``owner_user_id`` は解決した ``user_info["id"]`` だけから注入する。
  本文の ``owner="41"`` は正本の出自であり権限根拠ではない。admin でも
  client 指定の任意 owner は使えない。

保存（DI境界）:
- ``store_factory(authenticated_user_id)`` が request ごとに
  ``PostgresSharedCharacterStore(session_factory, authenticated_user_id=...)``
  を作る。既定の factory は ``app_instance._db_manager.get_sync_session()``
  （専用の未使用 sync Sessionを返す。``get_sync_session`` は
  ``src/memory/database.py`` で ``Session`` を返す実装）を使う。
  ``_db_manager`` が無い場合は本番 fallback を作らず 503 とする。
  JSON／in-memory adapter は合成試験だけに使い、本番 fallback にしない。
- service は同期のため、service 呼出し全体（store 構築・事前確認を含む）
  を ``asyncio.to_thread`` で worker へ offload し、sync transaction を
  async task 間で保持しない。

採用（adopt）について（追補 1794193058 の確定事項）:
- POST ``/adoptions`` はこの 41 HTTP router／OpenAPI に含めない。
  正本PG store は採用保存を 422 で拒否するため、採用可能に見える
  常時公開 route や in-memory fallback を公開しない。73/86 は
  GET ``/revisions/{revision_id}`` の検証済み結果を自分の transaction
  で明示採用する。core の AdoptSnapshotRequest／service は変更しない。

context（追補 1794193058 の確定事項）:
- GET ``/context`` は同じ資格 resolver で認証主体の自己確認だけを返す。
  最小body ``{canonical_owner: "41", owner_user_id: <検証済みid>,
  contract_version: <既存schema形>}``。contract_version は既存 schema
  の ``shared-characters/v1`` を使う（追補文中の ``'1'`` ではなく、
  他の成功応答と同じ既存 schema 形）。
- 全成功応答へ ``X-Shared-Character-Owner-Id``（検証済み主体 id）と
  ``Cache-Control: no-store`` を付ける。認証付き内容を共有 cache へ
  置かない。consumer は context と各対象 header の owner 一致を確認し、
  切替時は個別／cache scope を分離する。context は権限の発行／拡張では
  なく、既存認証主体の自己確認である。

エラー:
- Pydantic 層の 422（未知フィールド・型不正）は FastAPI 標準形式。
  service／contract 層の 422／409／404／403／503 は契約の固定
  ``error_body``（``api_dto.HTTP_STATUS_BY_CODE`` どおり）で返す。
  認証層の 401／503（主体解決）は既存 router と同じ
  FastAPI の HTTPException 形式で、status で区別する。

HTTP revision envelope と canonical document の差（追補 1794196107）:
- HTTP の revision 包み（POST /profiles・GET /revisions/{id} の
  ``revision``）は core の ``SharedCharacterRevision.to_dict()`` そのもの。
  含む鍵は revision_id／shared_id／revision／previous_revision_id／
  canonical_checksum／profile／created_at。包みの外に replayed と
  contract_version を付ける。
- canonical document（contracts/shared-characters/v1.json の最上位）は
  schema／contract_version／profile／revision／canonical_checksum／
  revision_id。HTTP 包みには shared_id／previous_revision_id／
  created_at があり、schema がない。HTTP 包みをそのまま canonical
  document として 73／86 へ渡してはならない。73／86 は GET
  /revisions/{revision_id} の検証済み結果を自分の transaction で明示採用し、
  canonical_checksum で照合する。

OpenAPI（追補 1794196107／1794196265）:
- profile／revision／listitem／asset は具体 Pydantic model で定義し、
  Literal／required fields を v1 契約と一致させる。request の profile は
  契約ルールの権威を service に残すため ``SkipValidation`` で素通しし、
  未知フィールドは契約 code（unknown_field）422、非41 owner は 403 の
  ままにする。schema だけが具体 model を参照する。
- response は JSONResponse 返却のため response_model の実行時検証を
  迂回する。model と実 body の一致は試験で担保する。
- 成功 200／201 と 401／403／404／409／422／503、成功応答の
  X-Shared-Character-Owner-Id／Cache-Control: no-store を responses へ
  反映する。422 は request 検証（FastAPI 標準形）と service 検証
  （契約 error_body）の 2 形があり、schema は契約形を示す。
- 正規 scripts/generate_openapi.py＋contracts/openapi/fastapi.json＋
  Web／Mobile 生成型はこの 20file 部分 snapshot では未取得のため未実施。
  9468ef2 の正本に存在しないのではない。生成物は手編集しない。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any, Callable, Literal, Optional

from src.api.operations import Operations, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SkipValidation, StrictInt

from ...shared_characters import (
    CONTRACT_VERSION,
    CheckUpdateRequest,
    RegisterSharedProfileRequest,
    SharedCharactersError,
    SharedCharacterService,
    error_body,
)
from ...shared_characters.api_dto import HTTP_STATUS_BY_CODE
from ...shared_characters.contract import (
    InvalidPayloadError,
    UnavailableError,
    _is_uuid,
)
from ...shared_characters.postgres_store import PostgresSharedCharacterStore
from ...shared_characters.store import SharedCharacterStore

logger = logging.getLogger(__name__)

PREFIX = "/api/shared-characters"
MAX_SAFE_INTEGER = 9007199254740991

OWNER_HEADER = "X-Shared-Character-Owner-Id"


# ── Pydantic request/response models（OpenAPI schema 用） ──────────────
# 契約ルールそのものは api_dto.from_dict と service が権威。Pydantic は
# 形状・型・OpenAPI schema を担当し、StrictInt で bool／文字列の
# 暗黙変換を拒否する（契約の bool 拒否と一致）。
#
# 具体 model は contracts/shared-characters/v1.json と一致させる。
# request の profile は SkipValidation で素通しする：Pydantic が先に
# 弾くと未知フィールドが契約 code（unknown_field）422 ではなく FastAPI
# 標準形になり、非41 owner が 403 ではなく 422 になるため。schema だけが
# 具体 model を参照し、実行時の検証は service が行う。
# response の model は JSONResponse 返却のため実行時検証を迂回する。
# model と実 body の一致は試験（test_shared_characters_api.py）で担保する。

UUID_PATTERN = (
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
SHA256_PATTERN = r"^[0-9a-f]{64}$"


class RepresentativeAssetModel(BaseModel):
    """v1 の RepresentativeAsset。wire の代表 asset metadata。"""

    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(min_length=1, max_length=200)
    asset_kind: Literal["image", "avatar", "reference"]
    asset_sha256: str = Field(
        min_length=64, max_length=64, pattern=SHA256_PATTERN
    )
    asset_size: StrictInt = Field(ge=0, le=MAX_SAFE_INTEGER)


class SharedCharacterProfileModel(BaseModel):
    """v1 の SharedCharacterProfile。required は v1 の required と同じ。"""

    model_config = ConfigDict(extra="forbid")

    shared_id: str = Field(pattern=UUID_PATTERN)
    kind: Literal["general", "u1"]
    base_shared_id: Optional[str] = Field(pattern=UUID_PATTERN)
    management_name: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    aliases: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        max_length=20
    )
    description: str = Field(max_length=4000)
    personality_summary: str = Field(max_length=1000)
    tone: str = Field(max_length=1000)
    example_messages: str = Field(max_length=4000)
    appearance: str = Field(max_length=2000)
    representative_asset: Optional[RepresentativeAssetModel]
    owner: Literal["41"]


class SharedCharacterRevisionModel(BaseModel):
    """HTTP revision envelope（core の SharedCharacterRevision.to_dict）。

    canonical document とは鍵が違う。schema は無く、shared_id／
    previous_revision_id／created_at がある。詳しくは module docstring。
    """

    model_config = ConfigDict(extra="forbid")

    revision_id: str = Field(pattern=UUID_PATTERN)
    shared_id: str = Field(pattern=UUID_PATTERN)
    revision: StrictInt = Field(ge=1, le=MAX_SAFE_INTEGER)
    previous_revision_id: Optional[str] = Field(pattern=UUID_PATTERN)
    canonical_checksum: str = Field(
        min_length=64, max_length=64, pattern=SHA256_PATTERN
    )
    profile: SharedCharacterProfileModel
    created_at: str


class SharedCharacterListItemModel(BaseModel):
    """共有一覧の1行（core の SharedCharacterListItem.to_dict）。"""

    model_config = ConfigDict(extra="forbid")

    shared_id: str = Field(pattern=UUID_PATTERN)
    management_name: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    aliases: list[str]
    kind: Literal["general", "u1"]
    base_shared_id: Optional[str] = Field(pattern=UUID_PATTERN)
    revision: StrictInt = Field(ge=1, le=MAX_SAFE_INTEGER)
    representative_asset: Optional[RepresentativeAssetModel]
    withdrawn: Optional[bool] = None
    head_revision_id: Optional[str] = None


class ErrorBodyModel(BaseModel):
    """v1 の ErrorBody（error_body() の ``error`` の中身）。"""

    model_config = ConfigDict(extra="forbid")

    code: Literal[
        "invalid_payload",
        "unknown_field",
        "invalid_checksum",
        "revision_conflict",
        "payload_mismatch",
        "not_found",
        "forbidden_owner",
        "unavailable",
        "storage_transaction_aborted",
    ]
    message: str
    http_status: Literal[403, 404, 409, 422, 503]


class ErrorResponseModel(BaseModel):
    """契約 error_body の wire 形。``{"error": {...}, "contract_version": ...}``。"""

    model_config = ConfigDict(extra="forbid")

    error: ErrorBodyModel
    contract_version: str


class HTTPExceptionBodyModel(BaseModel):
    """認証層 401 の wire 形（FastAPI の HTTPException 形式）。"""

    model_config = ConfigDict(extra="forbid")

    detail: str


class RequestValidationIssueModel(BaseModel):
    """FastAPI/Pydantic の入力検証エラー。追加の診断項目も保持する。"""

    model_config = ConfigDict(extra="allow")

    loc: list[str | int]
    msg: str
    type: str


class RequestValidationResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detail: list[RequestValidationIssueModel]


# 成功応答の headers（全成功応答へ付ける。schema へも反映する）。
SUCCESS_HEADERS = {
    OWNER_HEADER: {
        "description": "検証済み認証主体 id",
        "schema": {"type": "string"},
    },
    "Cache-Control": {
        "description": "認証付き内容は共有 cache へ置かない",
        "schema": {"type": "string", "enum": ["no-store"]},
    },
}


def _error_response_entry(description: str) -> dict:
    return {"model": ErrorResponseModel, "description": description}


def _unavailable_response_entry(description: str) -> dict:
    """保存層の契約エラーと認証層の HTTPException は同じ 503 を使う。"""
    return {
        "model": ErrorResponseModel | HTTPExceptionBodyModel,
        "description": description,
    }


def _validation_response_entry(description: str) -> dict:
    """契約検証と FastAPI のリクエスト検証は同じ 422 を使う。"""
    return {
        "model": ErrorResponseModel | RequestValidationResponseModel,
        "description": description,
    }


def _unauthorized_response_entry() -> dict:
    return {
        "model": HTTPExceptionBodyModel,
        "description": "認証主体が未解決（FastAPI の HTTPException 形式）",
    }


class RegisterProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # SkipValidation：schema は具体 model を参照し、実行時検証は service
    #（api_dto／service）が行う。未知フィールド・非41 owner の
    # 契約 error を変えないため。
    profile: Annotated[SharedCharacterProfileModel, SkipValidation]
    expected_revision: Optional[StrictInt] = Field(
        default=None, ge=0, le=MAX_SAFE_INTEGER
    )
    operation_key: Optional[str] = Field(default=None, max_length=200)


class CheckUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shared_id: str
    adopted_revision: StrictInt = Field(ge=0, le=MAX_SAFE_INTEGER)


class RevisionResponse(BaseModel):
    revision: SharedCharacterRevisionModel
    replayed: bool
    contract_version: str


class HeadResponse(BaseModel):
    shared_id: str
    head_revision_id: str
    head_revision: int
    head_checksum: str
    updated_at: str
    contract_version: str


class ListResponse(BaseModel):
    shared_characters: list[SharedCharacterListItemModel]
    contract_version: str


class CheckUpdateResponseModel(BaseModel):
    shared_id: str
    adopted_revision: int
    head_revision: Optional[int]
    head_revision_id: Optional[str]
    has_update: bool
    withdrawn: bool
    contract_version: str


class WithdrawResponse(BaseModel):
    shared_id: str
    withdrawn: bool
    contract_version: str


class ContextResponse(BaseModel):
    canonical_owner: str
    owner_user_id: str
    contract_version: str


# ── 内部ヘルパー ─────────────────────────────────────────────────────


def _error_response(error: SharedCharactersError) -> JSONResponse:
    status = getattr(error, "http_status", None) or HTTP_STATUS_BY_CODE.get(
        error.code, 400
    )
    return JSONResponse(content=error_body(error), status_code=status)


def _success(
    content: dict, owner_user_id: str, status_code: int = 200
) -> JSONResponse:
    """成功応答。検証済み主体 id と no-store を全成功応答へ付ける。"""
    return JSONResponse(
        content=content,
        status_code=status_code,
        headers={
            OWNER_HEADER: owner_user_id,
            "Cache-Control": "no-store",
        },
    )


def _default_store_factory(app_instance: Any) -> Callable[[str], SharedCharacterStore]:
    """本番用の store factory。DB が無ければ作らず 503 の原因にする。"""

    def factory(authenticated_user_id: str) -> PostgresSharedCharacterStore:
        db_manager = getattr(app_instance, "_db_manager", None)
        if db_manager is None:
            raise UnavailableError("共有キャラクターの保存に使用できるDBがありません")
        return PostgresSharedCharacterStore(
            lambda: db_manager.get_sync_session(),
            authenticated_user_id=authenticated_user_id,
        )

    return factory


def build_shared_characters_router(
    app_instance: Any,
    require_auth: Callable[..., Any],
    *,
    store_factory: Optional[Callable[[str], SharedCharacterStore]] = None,
) -> Operations:
    """共有キャラクター正本の APIRouter を構築する。

    認証境界（追補 1794196107／確定チェックリスト 1794197986）:
    唯一の認証境界は ``_resolve_owner_user_id`` による厳格主体解決
    （``app_instance._get_user_info_from_request(request,
    raise_on_db_error=True)``）である。``require_auth`` 引数は配線互換の
    ために受け取るだけで、どの endpoint にも ``Depends`` として付けない。
    旧 guard を先に付けると、長期token／JWT／cookie の DB 障害が
    ``raise_on_db_error=False`` で None／False になって先に 401 へ変換され、
    厳格 resolver が 0 回のまま DB 障害が 401 化けする。未解決は 401、
    認証DB障害は 503。
    """

    if not callable(getattr(app_instance, "_get_user_info_from_request", None)):
        raise RuntimeError(
            "shared-characters router には _get_user_info_from_request "
            "を持つ app_instance が必要です"
        )
    factory = store_factory or _default_store_factory(app_instance)

    router = Operations(
        prefix=PREFIX,
        tags=["shared-characters"],
    )

    async def _resolve_owner_user_id(request: Request) -> str:
        """認証済み主体を確定する。未解決は 401、認証DB障害は 503。

        依存解決の段階で 401／503 を返すため、body 検証より先に認証が
        評価される（旧 require_auth 配線と同じ順序）。
        """
        try:
            user_info = await app_instance._get_user_info_from_request(
                request, raise_on_db_error=True
            )
        except Exception as exc:
            logger.warning("共有キャラクター認証の解決に失敗しました: %s", exc)
            raise HTTPException(
                status_code=503, detail="認証DBに到達できません"
            ) from exc
        if not user_info or not user_info.get("id"):
            raise HTTPException(status_code=401, detail="Unauthorized")
        return str(user_info["id"])

    def _run_service(call):
        """service 呼出し全体を worker で実行する。DB 未初期化は 503。"""
        try:
            return call()
        except RuntimeError as exc:
            raise UnavailableError("41正本の保存に到達できません") from exc

    def _service(owner_user_id: str) -> SharedCharacterService:
        return SharedCharacterService(factory(owner_user_id))

    async def _register(
        owner_user_id: str,
        profile_data: Any,
        expected_revision: Optional[int],
        operation_key: Optional[str],
    ):
        """登録し、再送（replayed）かどうかを返す。

        前状態の読取と service 登録を同じ ``store.transaction()`` の中で
        行う。PG は owner 単位の advisory lock で直列化され、in-memory は
        RLock で直列化されるため、後続の呼出しは先行 commit 済みの
        前状態（operation 記録・head）を見る。
        - operation_key の再送：transaction 内で ``lookup_operation`` を
          先に読む。記録があれば service は記録済み revision を返すので
          replayed=True。v1 を登録→v2 へ更新→v1 の要求を同じ operation で
          再送しても head は v2 のままだが、記録があるので 200／true になる。
        - 同内容の再登録（operation_key なし）：head_before と返却 revision
          の一致で判定する。
        - 新規：記録なし・head 不一致 → replayed=False（201）。
        無効な operation_key（空・空白）は service が 422 にするため、
        ここでは pre-lookup しない。
        """

        def call():
            store = factory(owner_user_id)
            service = SharedCharacterService(store)
            shared_id = (
                profile_data.get("shared_id")
                if isinstance(profile_data, dict)
                else None
            )
            key = (
                operation_key
                if isinstance(operation_key, str) and operation_key.strip()
                else None
            )
            with store.transaction():
                recorded_before = None
                if key is not None:
                    recorded_before = store.lookup_operation(key)
                head_before = None
                if isinstance(shared_id, str) and _is_uuid(shared_id):
                    head_before = store.get_head(shared_id)
                revision = service.register_profile(
                    profile_data,
                    expected_revision=expected_revision,
                    operation_key=operation_key,
                )
            replayed = recorded_before is not None or (
                head_before is not None
                and head_before.head_revision_id == revision.revision_id
            )
            return revision, replayed

        return await asyncio.to_thread(_run_service, call)

    # ── context（認証主体の自己確認） ──────────────────────────────

    @router.get(
        "/context",
        response_model=ContextResponse,
        responses={
            200: {
                "model": ContextResponse,
                "description": "認証主体の自己確認",
                "headers": SUCCESS_HEADERS,
            },
            401: _unauthorized_response_entry(),
            503: {"model": HTTPExceptionBodyModel, "description": "認証DBに到達できない"},
        },
    )
    async def get_context_endpoint(
        owner_user_id: str = Depends(_resolve_owner_user_id),
    ):
        """認証済み主体の自己確認を返す。権限の発行／拡張ではない。"""
        return _success(
            {
                "canonical_owner": "41",
                "owner_user_id": owner_user_id,
                "contract_version": CONTRACT_VERSION,
            },
            owner_user_id,
        )

    # ── 登録 ───────────────────────────────────────────────────────

    @router.post(
        "/profiles",
        response_model=RevisionResponse,
        responses={
            200: {
                "model": RevisionResponse,
                "description": "再送（既存版を返す）",
                "headers": SUCCESS_HEADERS,
            },
            201: {
                "model": RevisionResponse,
                "description": "新規版を作成",
                "headers": SUCCESS_HEADERS,
            },
            401: _unauthorized_response_entry(),
            403: _error_response_entry("正本の owner が 41 でない"),
            409: _error_response_entry(
                "更新競合／同じ operation_key で別要求が登録済み"
            ),
            422: _validation_response_entry(
                "不正payload／未知フィールド／不正checksum"
            ),
            503: _unavailable_response_entry("41正本の保存に到達できない"),
        },
    )
    async def register_profile_endpoint(
        body: RegisterProfileBody,
        owner_user_id: str = Depends(_resolve_owner_user_id),
    ):
        """共有profileを新規版として登録する。"""
        try:
            # model_dump() は SkipValidation の profile を直列化しようとして
            # Pydantic の警告を出すため、3 field をそのまま渡す。
            # from_dict が受け取る形は model_dump() と同じ。
            dto = RegisterSharedProfileRequest.from_dict(
                {
                    "profile": body.profile,
                    "expected_revision": body.expected_revision,
                    "operation_key": body.operation_key,
                }
            )
            revision, replayed = await _register(
                owner_user_id,
                dto.profile,
                dto.expected_revision,
                dto.operation_key,
            )
            return _success(
                {
                    "revision": revision.to_dict(),
                    "replayed": replayed,
                    "contract_version": CONTRACT_VERSION,
                },
                owner_user_id,
                status_code=200 if replayed else 201,
            )
        except SharedCharactersError as error:
            return _error_response(error)
        except Exception as exc:  # pragma: no cover - 予期しない失敗は 500
            logger.exception("共有キャラクター登録で予期しない失敗: %s", exc)
            raise HTTPException(status_code=500, detail="内部エラーです")

    # ── 一覧（本文は返さない） ─────────────────────────────────────

    @router.get(
        "/profiles",
        response_model=ListResponse,
        responses={
            200: {
                "model": ListResponse,
                "description": "共有一覧（本文なし）",
                "headers": SUCCESS_HEADERS,
            },
            401: _unauthorized_response_entry(),
            503: _unavailable_response_entry("41正本の保存に到達できない"),
        },
    )
    async def list_profiles_endpoint(
        include_withdrawn: bool = False,
        owner_user_id: str = Depends(_resolve_owner_user_id),
    ):
        """共有キャラクター一覧を取得する（ID／管理表示名／版／代表assetのみ）。"""
        try:
            def call():
                return _service(owner_user_id).list_shared(include_withdrawn=include_withdrawn)

            items = await asyncio.to_thread(_run_service, call)
            return _success(
                {
                    "shared_characters": items,
                    "contract_version": CONTRACT_VERSION,
                },
                owner_user_id,
            )
        except SharedCharactersError as error:
            return _error_response(error)
        except Exception as exc:  # pragma: no cover - 予期しない失敗は 500
            logger.exception("共有キャラクター一覧取得で予期しない失敗: %s", exc)
            raise HTTPException(status_code=500, detail="内部エラーです")

    # ── head読出し ─────────────────────────────────────────────────

    @router.get(
        "/profiles/{shared_id}",
        response_model=HeadResponse,
        responses={
            200: {
                "model": HeadResponse,
                "description": "現head（metadataのみ）",
                "headers": SUCCESS_HEADERS,
            },
            401: _unauthorized_response_entry(),
            404: _error_response_entry("共有キャラクターが無い"),
            422: _error_response_entry("shared_id はcanonical UUIDです"),
            503: _unavailable_response_entry("41正本の保存に到達できない"),
        },
    )
    async def get_head_endpoint(
        shared_id: str,
        owner_user_id: str = Depends(_resolve_owner_user_id),
    ):
        """共有キャラクターの現headを取得する（metadataのみ）。"""
        try:
            if not _is_uuid(shared_id):
                raise InvalidPayloadError("shared_id はcanonical UUIDです")

            def call():
                return _service(owner_user_id).get_head(shared_id)

            head = await asyncio.to_thread(_run_service, call)
            content = head.to_dict()
            content["contract_version"] = CONTRACT_VERSION
            return _success(content, owner_user_id)
        except SharedCharactersError as error:
            return _error_response(error)
        except Exception as exc:  # pragma: no cover - 予期しない失敗は 500
            logger.exception("共有キャラクターhead取得で予期しない失敗: %s", exc)
            raise HTTPException(status_code=500, detail="内部エラーです")

    # ── 過去版読出し ───────────────────────────────────────────────

    @router.get(
        "/revisions/{revision_id}",
        response_model=RevisionResponse,
        responses={
            200: {
                "model": RevisionResponse,
                "description": "指定revision（採用元の全文書profileを含む）",
                "headers": SUCCESS_HEADERS,
            },
            401: _unauthorized_response_entry(),
            404: _error_response_entry("指定revisionが無い"),
            422: _error_response_entry("revision_id はcanonical UUIDです"),
            503: _unavailable_response_entry("41正本の保存に到達できない"),
        },
    )
    async def get_revision_endpoint(
        revision_id: str,
        owner_user_id: str = Depends(_resolve_owner_user_id),
    ):
        """過去版を含む指定revisionを取得する（採用元の全文書profileを含む）。"""
        try:
            if not _is_uuid(revision_id):
                raise InvalidPayloadError("revision_id はcanonical UUIDです")

            def call():
                return _service(owner_user_id).get_revision(revision_id)

            revision = await asyncio.to_thread(_run_service, call)
            return _success(
                {
                    "revision": revision.to_dict(),
                    "replayed": False,
                    "contract_version": CONTRACT_VERSION,
                },
                owner_user_id,
            )
        except SharedCharactersError as error:
            return _error_response(error)
        except Exception as exc:  # pragma: no cover - 予期しない失敗は 500
            logger.exception("共有キャラクターrevision取得で予期しない失敗: %s", exc)
            raise HTTPException(status_code=500, detail="内部エラーです")

    @router.get(
        "/profiles/{shared_id}/revisions/{revision}",
        response_model=RevisionResponse,
        responses={
            200: {
                "model": RevisionResponse,
                "description": "版番号で指定したrevision（採用元の全文書profileを含む）",
                "headers": SUCCESS_HEADERS,
            },
            401: _unauthorized_response_entry(),
            404: _error_response_entry("指定revisionが無い"),
            422: _error_response_entry("shared_id はcanonical UUID、revision は1以上の整数です"),
            503: _unavailable_response_entry("41正本の保存に到達できない"),
        },
    )
    async def get_revision_by_number_endpoint(
        shared_id: str,
        revision: str,
        owner_user_id: str = Depends(_resolve_owner_user_id),
    ):
        """共有キャラクターの版番号で過去版を取得する（旧版の指定取得用）。"""
        try:
            if not _is_uuid(shared_id):
                raise InvalidPayloadError("shared_id はcanonical UUIDです")
            if not revision.isascii() or not revision.isdigit() or len(revision) > 16:
                raise InvalidPayloadError("revision は1以上の整数です")
            number = int(revision)

            def call():
                return _service(owner_user_id).get_revision_by_number(shared_id, number)

            found = await asyncio.to_thread(_run_service, call)
            return _success(
                {
                    "revision": found.to_dict(),
                    "replayed": False,
                    "contract_version": CONTRACT_VERSION,
                },
                owner_user_id,
            )
        except SharedCharactersError as error:
            return _error_response(error)
        except Exception as exc:  # pragma: no cover - 予期しない失敗は 500
            logger.exception("共有キャラクター版番号取得で予期しない失敗: %s", exc)
            raise HTTPException(status_code=500, detail="内部エラーです")

    # ── 更新比較 ───────────────────────────────────────────────────

    @router.post(
        "/check-update",
        response_model=CheckUpdateResponseModel,
        responses={
            200: {
                "model": CheckUpdateResponseModel,
                "description": "採用版に対する更新有無",
                "headers": SUCCESS_HEADERS,
            },
            401: _unauthorized_response_entry(),
            404: _error_response_entry("共有キャラクターが無い"),
            422: _validation_response_entry("不正payload"),
            503: _unavailable_response_entry("41正本の保存に到達できない"),
        },
    )
    async def check_update_endpoint(
        body: CheckUpdateBody,
        owner_user_id: str = Depends(_resolve_owner_user_id),
    ):
        """採用版に対する更新有無を返す。"""
        try:
            dto = CheckUpdateRequest.from_dict(body.model_dump())

            def call():
                return _service(owner_user_id).check_update(
                    dto.shared_id, dto.adopted_revision
                )

            result = await asyncio.to_thread(_run_service, call)
            result["contract_version"] = CONTRACT_VERSION
            return _success(result, owner_user_id)
        except SharedCharactersError as error:
            return _error_response(error)
        except Exception as exc:  # pragma: no cover - 予期しない失敗は 500
            logger.exception("共有キャラクター更新比較で予期しない失敗: %s", exc)
            raise HTTPException(status_code=500, detail="内部エラーです")

    # ── 撤回 ───────────────────────────────────────────────────────

    @router.post(
        "/profiles/{shared_id}/withdraw",
        response_model=WithdrawResponse,
        responses={
            200: {
                "model": WithdrawResponse,
                "description": "正本の撤回",
                "headers": SUCCESS_HEADERS,
            },
            401: _unauthorized_response_entry(),
            404: _error_response_entry("共有キャラクターが無い"),
            422: _error_response_entry("shared_id はcanonical UUIDです"),
            503: _unavailable_response_entry("41正本の保存に到達できない"),
        },
    )
    async def withdraw_profile_endpoint(
        shared_id: str,
        owner_user_id: str = Depends(_resolve_owner_user_id),
    ):
        """正本を撤回する。参照snapshotは消さない。"""
        try:
            if not _is_uuid(shared_id):
                raise InvalidPayloadError("shared_id はcanonical UUIDです")

            def call():
                _service(owner_user_id).withdraw_shared_character(shared_id)

            await asyncio.to_thread(_run_service, call)
            return _success(
                {
                    "shared_id": shared_id,
                    "withdrawn": True,
                    "contract_version": CONTRACT_VERSION,
                },
                owner_user_id,
            )
        except SharedCharactersError as error:
            return _error_response(error)
        except Exception as exc:  # pragma: no cover - 予期しない失敗は 500
            logger.exception("共有キャラクター撤回で予期しない失敗: %s", exc)
            raise HTTPException(status_code=500, detail="内部エラーです")

    return router
