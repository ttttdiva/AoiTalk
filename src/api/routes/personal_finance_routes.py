"""Authenticated owner-only finance entry, statement import, snapshot and receipt routes."""

from __future__ import annotations

import base64
import binascii
import inspect
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from src.api.operations import Depends, Application, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from ...services.personal_finance_attachment_source import FinanceAttachmentSourceError
from ...services.personal_finance_contracts import (
    FinanceActorNotAllowed,
    FinanceConflict,
    FinanceContractError,
    FinanceDigestMismatch,
    FinanceDuplicateRowRef,
    FinanceInputError,
    FinanceNotFound,
    FinanceRow,
    FinanceSource,
    FinanceStateConflict,
    compute_confirmed_digest,
    finance_owner_actor,
)
from ...services.personal_finance_dataset import PersonalFinanceDatasetService
from ...services.personal_finance_import_service import PersonalFinanceImportService
from ...services.personal_finance_receipt_service import (
    PersonalFinanceReceiptService,
    ReceiptProcessorRoute,
    ReceiptTextProcessor,
)
from ...services.personal_finance_service import PersonalFinanceService, SqlPersonalFinanceRepository
from ...services.personal_finance_summary import summarize_finance_snapshot
from ...services.personal_finance_summary import FinanceSummaryOverflowError
from ...services.search_sources import SearchScope, SearchSourceResolver
from ...services.turn_context import reset_turn_context, set_turn_context
from .personal_ledger_routes import require_interactive_owner

_KEY_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class FinanceEntryPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row: dict[str, Any]
    source: dict[str, Any] | None = None


class FinanceEntryPreviewResponse(BaseModel):
    row: dict[str, Any]
    source: dict[str, Any] | None
    confirmed_digest: str


class FinanceEntryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row: dict[str, Any]
    source: dict[str, Any] | None = None
    confirmed_digest: str = Field(pattern=_SHA256_PATTERN, strict=True)
    owner_confirmed: Literal[True]
    idempotency_key: str = Field(pattern=_KEY_PATTERN, strict=True)


class FinanceEntryOut(BaseModel):
    row_ref: UUID
    occurred_on: str
    kind: str
    amount_minor: int
    currency: str
    account_alias: str
    category: str | None
    description: str | None = None
    memo: str | None = None
    origin_kind: Literal["manual", "statement_import", "receipt"] = "manual"
    source: dict[str, Any] | None
    confirmed_digest: str
    confirmed_by_kind: Literal["user_action"]


class FinanceImportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["auto", "mf_me_csv", "moneytree_csv"] = "auto"
    file_name: str = Field(min_length=1, max_length=255)
    content_base64: str
    column_map: dict[str, str] | None = None
    default_account_alias: str | None = Field(default=None, max_length=64)
    idempotency_key: str = Field(pattern=_KEY_PATTERN, strict=True)


class FinanceImportSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_no: int = Field(ge=1)
    row: dict[str, Any]
    duplicate_confirmed: bool = False


class FinanceImportPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selections: list[FinanceImportSelection] = Field(min_length=1, max_length=500)


class FinanceImportRegister(FinanceImportPreview):
    confirmation_digest: str = Field(pattern=_SHA256_PATTERN, strict=True)
    owner_confirmed: Literal[True]
    idempotency_key: str = Field(pattern=_KEY_PATTERN, strict=True)


class FinanceImportExclude(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=200)
    idempotency_key: str = Field(pattern=_KEY_PATTERN, strict=True)


class FinanceImportBatchOut(BaseModel):
    batch_ref: UUID | None
    provider: str
    file_name: str
    source_sha256: str
    encoding: str | None
    row_count: int
    counts: dict[str, int]
    needs_mapping: bool
    headers: list[str]
    column_map: dict[str, str]
    missing_fields: list[str]
    replayed: bool
    created_at: datetime | None


class FinanceImportBatchSummary(BaseModel):
    batch_ref: UUID
    provider: str
    file_name: str
    source_sha256: str
    row_count: int
    registered_count: int
    excluded_count: int
    created_at: datetime | None


class FinanceImportBatchPage(BaseModel):
    batches: list[FinanceImportBatchSummary]


class FinanceImportCandidateOut(BaseModel):
    kind: Literal["entry", "import_row", "receipt"]
    score: int
    confidence: Literal["high", "medium", "low"]
    reasons: list[str]
    row_ref: str | None
    batch_ref: str | None
    line_no: int | None
    receipt_candidate_ref: str | None
    occurred_on: str
    amount_minor: int
    currency: str
    account_alias: str | None
    description: str | None


class FinanceImportMatchOut(BaseModel):
    status: str
    candidates: list[FinanceImportCandidateOut]


class FinanceImportRowOut(BaseModel):
    line_no: int
    row_ref: UUID
    status: str
    selectable: bool
    proposal: dict[str, Any]
    signed_amount: int | None
    flags: list[str]
    review_reasons: list[str]
    match: FinanceImportMatchOut
    decision: str | None
    source: dict[str, Any]


class FinanceImportRowDetail(FinanceImportRowOut):
    batch_ref: UUID


class FinanceImportRowPage(BaseModel):
    rows: list[FinanceImportRowOut]
    total: int
    counts: dict[str, int]


class FinanceImportReviewPlan(BaseModel):
    batch_ref: UUID
    ready_to_review: list[int]
    needs_duplicate_review: list[int]
    needs_correction: list[int]
    excluded: list[int]
    counts: dict[str, int]
    effective_ledger_change: Literal[False]
    requires_owner_confirmation: Literal[True]


class FinanceImportRegisterPreviewRow(BaseModel):
    line_no: int
    row: dict[str, Any]
    confirmed_digest: str
    duplicate_required: bool
    duplicate_confirmed: bool
    match: FinanceImportMatchOut


class FinanceImportRegisterPreviewOut(BaseModel):
    batch_ref: UUID
    rows: list[FinanceImportRegisterPreviewRow]
    confirmation_digest: str


class FinanceImportRegisterResultRow(BaseModel):
    line_no: int
    row_ref: UUID
    replayed: bool


class FinanceImportRegisterOut(BaseModel):
    batch_ref: UUID
    results: list[FinanceImportRegisterResultRow]
    replayed: bool


class FinanceImportExcludeOut(BaseModel):
    batch_ref: UUID
    line_no: int
    decision: Literal["excluded"]
    replayed: bool


class FinanceReceiptLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt_candidate_ref: UUID


class FinanceReceiptLinkConfirm(FinanceReceiptLinkRequest):
    confirmed_digest: str = Field(pattern=_SHA256_PATTERN, strict=True)
    owner_confirmed: Literal[True]
    idempotency_key: str = Field(pattern=_KEY_PATTERN, strict=True)


class FinanceReceiptLinkPreviewOut(BaseModel):
    batch_ref: UUID
    line_no: int
    row_ref: UUID
    supersedes_row_ref: UUID
    row: dict[str, Any]
    source: dict[str, Any]
    additional_sources: list[dict[str, Any]]
    confirmed_digest: str
    effective_amount_change: Literal[False]


class FinanceReceiptLinkOut(BaseModel):
    batch_ref: UUID
    line_no: int
    row_ref: UUID
    replayed: bool


class FinanceEntryCorrectionValues(BaseModel):
    """訂正で直す項目。送った項目だけを直し、省いた項目は元の値のまま（null は空にする）。"""

    model_config = ConfigDict(extra="forbid")
    # 既定値は「送らなかった」の印（``exclude_unset`` で落とす）。送った null は検証で拒否する。
    occurred_on: str = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    kind: Literal["income", "expense"] = Field(default=None)
    amount_minor: int = Field(default=None, ge=1, strict=True)
    currency: str = Field(default=None, pattern=r"^[A-Z]{3}$")
    account_alias: str = Field(default=None, min_length=1, max_length=64)
    category: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=200)
    memo: str | None = Field(default=None, max_length=200)


class FinanceEntryCorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row: FinanceEntryCorrectionValues


class FinanceEntryCorrectionConfirm(FinanceEntryCorrectionRequest):
    confirmed_digest: str = Field(pattern=_SHA256_PATTERN, strict=True)
    owner_confirmed: Literal[True]
    idempotency_key: str = Field(pattern=_KEY_PATTERN, strict=True)


class FinanceEntryCorrectionPreviewOut(BaseModel):
    row_ref: UUID
    supersedes_row_ref: UUID
    row: dict[str, Any]
    source: dict[str, Any] | None
    additional_sources: list[dict[str, Any]]
    changed_fields: list[str]
    confirmed_digest: str


class FinanceEntryCorrectionOut(BaseModel):
    row_ref: UUID
    replayed: bool


class FinanceEntrySourceOut(BaseModel):
    kind: Literal["statement_csv", "receipt", "other"]
    source_ref: UUID
    source_sha256: str = Field(pattern=_SHA256_PATTERN)
    mime_type: str
    byte_size: int
    locator: dict[str, Any] | None = None
    match_reasons: list[str] = Field(default_factory=list)
    current: bool
    receipt_candidate_ref: UUID | None = None


class FinanceEntrySourcePage(BaseModel):
    sources: list[FinanceEntrySourceOut]


class FinanceSourceTextOut(BaseModel):
    text: str


class FinanceEntryPage(BaseModel):
    entries: list[FinanceEntryOut]


class FinanceEntryWriteResponse(BaseModel):
    entry: FinanceEntryOut
    replayed: bool


class FinanceDatasetAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_refs: list[UUID] = Field(min_length=1, max_length=1000)
    owner_confirmed: Literal[True]
    idempotency_key: str = Field(pattern=_KEY_PATTERN, strict=True)


class FinanceDatasetOut(BaseModel):
    dataset_ref: UUID
    member_count: int
    complete: bool
    members_digest: str
    replayed: bool = False


class FinanceDatasetPage(BaseModel):
    datasets: list[FinanceDatasetOut]


class PersonalFinanceSummaryTotalOut(BaseModel):
    currency: str
    income_minor: int
    expense_minor: int
    record_count: int


class FinanceSummaryResponse(BaseModel):
    snapshot_digest: str
    totals: list[PersonalFinanceSummaryTotalOut]
    duplicate_candidates: list[UUID]
    needs_review: list[str]


class ReceiptSourceOut(BaseModel):
    source_ref: UUID
    source_sha256: str = Field(pattern=_SHA256_PATTERN)
    mime_type: str
    byte_size: int


class ReceiptEvidenceOut(BaseModel):
    source_ref: UUID
    source_sha256: str = Field(pattern=_SHA256_PATTERN)
    page: int | None
    span_start: int
    span_end: int


class ReceiptSourcePreviewOut(BaseModel):
    text: str
    evidence: list[ReceiptEvidenceOut]


class ReceiptAcceptedRowOut(BaseModel):
    row_ref: UUID
    occurred_on: str
    kind: str
    amount_minor: int
    currency: str
    account_alias: str
    category: str | None


class ReceiptCandidateOut(BaseModel):
    candidate_ref: UUID
    revision: int
    confirmed_digest: str = Field(pattern=_SHA256_PATTERN)
    source: ReceiptSourceOut
    fields: dict[str, Any]
    needs_review: list[str]
    status: Literal["pending", "accepted"]
    possible_duplicate: bool
    source_text: str
    parser_version: str
    accepted_row: ReceiptAcceptedRowOut | None


class ReceiptCandidatePage(BaseModel):
    candidates: list[ReceiptCandidateOut]


class ReceiptCandidateProposalOut(BaseModel):
    status: Literal[
        "candidate_needs_review", "processor_unavailable", "processor_failed", "no_text", "no_candidate"
    ]
    effective_ledger_change: Literal[False]
    candidate_ref: UUID | None = None
    needs_review: bool | None = None
    fields: dict[str, Any] | None = None
    review_reasons: list[str] | None = None
    source_ref: UUID | None = None
    source_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    replayed: bool | None = None


class ReceiptConfirmationPreviewOut(BaseModel):
    candidate_ref: UUID
    revision: int
    confirmed_digest: str = Field(pattern=_SHA256_PATTERN)
    row: ReceiptAcceptedRowOut
    source: ReceiptSourceOut
    possible_duplicate: bool
    duplicate_entry_refs: list[UUID]
    duplicate_scan_incomplete: bool


class ReceiptCandidateAcceptanceOut(BaseModel):
    candidate_ref: UUID
    revision: int
    confirmed_digest: str = Field(pattern=_SHA256_PATTERN)
    status: Literal["accepted"]
    entry_refs: list[UUID]
    replayed: bool


class ReceiptCandidateProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_ref: UUID
    source_sha256: str = Field(pattern=_SHA256_PATTERN, strict=True)
    idempotency_key: UUID


class ReceiptConfirmationPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, le=1_000_000, strict=True)
    candidate_digest: str = Field(pattern=_SHA256_PATTERN, strict=True)
    row: dict[str, Any]


class ReceiptCandidateConfirmation(ReceiptConfirmationPreview):
    confirmed_digest: str = Field(pattern=_SHA256_PATTERN, strict=True)
    duplicate_confirmed: bool = False
    owner_confirmed: Literal[True]
    idempotency_key: UUID


def _entry_out(view: Any) -> FinanceEntryOut:
    return FinanceEntryOut(
        row_ref=view.row_ref,
        occurred_on=view.occurred_on,
        kind=view.kind,
        amount_minor=view.amount_minor,
        currency=view.currency,
        account_alias=view.account_alias,
        category=view.category,
        description=view.description,
        memo=view.memo,
        origin_kind=view.origin_kind,
        source=view.source,
        confirmed_digest=view.content_digest,
        confirmed_by_kind="user_action",
    )


def _dataset_out(view: Any) -> FinanceDatasetOut:
    return FinanceDatasetOut(
        dataset_ref=view.dataset_ref,
        member_count=view.member_count,
        complete=view.complete,
        members_digest=view.members_digest,
        replayed=view.replayed,
    )


def _finance_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (FinanceConflict, FinanceDuplicateRowRef, FinanceDigestMismatch)):
        return HTTPException(409, "finance_conflict")
    if isinstance(exc, FinanceActorNotAllowed):
        return HTTPException(403, "owner_action_required")
    if isinstance(exc, FinanceContractError):
        return HTTPException(422, "finance_validation")
    return HTTPException(400, "finance_operation_failed")


def _import_http_error(exc: Exception) -> HTTPException:
    """取込の拒否は画面が扱える安定コードで返す（コードは固定文字列で、内容を含まない）。"""

    if isinstance(exc, FinanceActorNotAllowed):
        return HTTPException(403, "owner_action_required")
    if isinstance(exc, FinanceNotFound):
        return HTTPException(404, str(exc) or "import_not_found")
    if isinstance(exc, FinanceStateConflict):
        return HTTPException(409, str(exc) or "finance_conflict")
    if isinstance(exc, FinanceInputError):
        return HTTPException(422, str(exc) or "finance_validation")
    return _finance_http_error(exc)


def _receipt_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (FinanceConflict, FinanceDuplicateRowRef)):
        return HTTPException(409, "finance_conflict")
    if isinstance(exc, FinanceActorNotAllowed):
        return HTTPException(403, "owner_action_required")
    if isinstance(exc, FinanceContractError):
        return HTTPException(422, "finance_validation")
    from ...services.personal_ledger_service import (
        LedgerConflictError,
        LedgerError,
        LedgerNotFoundError,
        LedgerPermissionError,
        LedgerValidationError,
    )

    if isinstance(exc, FinanceAttachmentSourceError):
        return HTTPException(409 if exc.code == "source_hash_mismatch" else 404, exc.code)
    if isinstance(exc, LedgerNotFoundError):
        return HTTPException(404, exc.code)
    if isinstance(exc, LedgerConflictError):
        return HTTPException(409, exc.code)
    if isinstance(exc, LedgerPermissionError):
        return HTTPException(403, exc.code)
    if isinstance(exc, LedgerValidationError):
        return HTTPException(422, exc.code)
    if isinstance(exc, LedgerError):
        return HTTPException(400, exc.code)
    return HTTPException(400, "receipt_operation_failed")


async def require_personal_owner(server, request: Request) -> str:
    # Web セッションは既存の require_interactive_owner (Cookie必須・Bearer拒否) をそのまま使う。
    if request.headers.get("cookie") or "authorization" not in request.headers:
        return await require_interactive_owner(server, request)
    # Native Mobile は Cookie なしの対話的 access JWT のみ許可する（長期APIトークン・内部転送・Agent主体は拒否）。
    if "x-internal-auth" in request.headers or getattr(server, "auth_enabled", True) is False:
        raise HTTPException(401, "本人の対話的セッションが必要です")
    bearer_supplied, bearer = server._get_bearer_token_from_request(request)
    if not bearer_supplied or not bearer or "." not in bearer:
        raise HTTPException(401, "本人の対話的セッションが必要です")
    from ..auth_service import get_auth_service
    from ..server_parts.auth_mixin import LONG_LIVED_TOKEN_PREFIX

    if bearer.startswith(LONG_LIVED_TOKEN_PREFIX):
        raise HTTPException(401, "長期APIトークンでは個人財務を操作できません")
    payload = get_auth_service().verify_token(bearer)
    if getattr(payload, "type", None) != "access" or not server._jwt_payload_allows_access(
        payload, raise_on_db_error=True
    ):
        raise HTTPException(401, "本人の対話的アクセストークンが必要です")
    scope = dict(request.scope)
    scope["headers"] = [
        (key, value)
        for key, value in request.scope.get("headers", [])
        if key.lower() not in {b"x-internal-auth", b"cookie"} and not key.lower().startswith(b"x-forwarded-")
    ]
    user = await server._get_user_info_from_request(Request(scope), raise_on_db_error=True)
    if not user:
        raise HTTPException(401, "本人の対話的セッションが必要です")
    if (
        user.get("_authority_source") != "bearer"
        or user.get("is_agent")
        or any(user.get(key) not in {None, "", "human", "user"} for key in ("actor_type", "principal_kind"))
    ):
        raise HTTPException(403, "個人台帳は本人の対話的セッションからのみ操作できます")
    try:
        return str(UUID(str(user["id"])))
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(401, "セッションのユーザーIDが不正です") from exc


def register_personal_finance_routes(
    app: Application,
    server,
    *,
    finance_service: PersonalFinanceService | None = None,
    dataset_service: PersonalFinanceDatasetService | None = None,
    receipt_service: PersonalFinanceReceiptService | None = None,
    import_service: PersonalFinanceImportService | None = None,
    receipt_runtime_provider=None,
    resolver_factory=None,
) -> None:
    """Register the source-level routes; server registration is owned by integration."""

    session_factory = lambda: server._db_manager.get_session()
    entries = finance_service or PersonalFinanceService(SqlPersonalFinanceRepository(session_factory))
    datasets = dataset_service or PersonalFinanceDatasetService(session_factory)
    receipts = receipt_service or PersonalFinanceReceiptService(session_factory, finance_service=entries)
    imports = import_service or PersonalFinanceImportService(session_factory)

    def no_store(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Pragma"] = "no-cache"

    async def _interactive_owner(request: Request) -> str:
        return await require_personal_owner(server, request)

    async def owner(request: Request, response: Response) -> str:
        no_store(response)
        owner_id = await _interactive_owner(request)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media_type != "application/json" or request.headers.get("sec-fetch-site") == "cross-site":
                raise HTTPException(403, "same_origin_json_required")
        return owner_id

    async def guard_for(request: Request, owner_id: str):
        current = await _interactive_owner(request)
        if current != owner_id:
            raise HTTPException(403, "owner_scope_changed")

    async def open_resolver(owner_id: str):
        if resolver_factory is not None:
            resolver = resolver_factory(UUID(owner_id))
            if inspect.isawaitable(resolver):
                resolver = await resolver
            return None, resolver
        session = server._db_manager.get_session()
        if inspect.isawaitable(session):
            session = await session
        resolver = SearchSourceResolver(
            session,
            SearchScope(
                user_id=UUID(owner_id),
                project_id=None,
                project_scope_restricted=True,
            ),
        )
        return session, resolver

    async def close_session(session) -> None:
        if session is not None:
            result = session.close()
            if inspect.isawaitable(result):
                await result

    def operation_guard(request: Request, owner_id: str):
        async def guard():
            await guard_for(request, owner_id)

        return guard

    @app.post("/api/personal-finance/imports", response_model=FinanceImportBatchOut, status_code=201)
    async def create_import(body: FinanceImportCreate, request: Request, response: Response,
                            owner_id: str = Depends(owner)):
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise HTTPException(422, "invalid_base64") from None
        if not content:
            raise HTTPException(422, "statement_size_invalid")
        try:
            result = await imports.create_batch(
                finance_owner_actor(UUID(owner_id)), file_name=body.file_name, content=content,
                provider=body.provider, column_map=body.column_map,
                default_account_alias=body.default_account_alias, idempotency_key=body.idempotency_key,
                guard=operation_guard(request, owner_id),
            )
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None
        if result.get("replayed") or result.get("needs_mapping"):
            response.status_code = 200
        return result

    @app.get("/api/personal-finance/imports", response_model=FinanceImportBatchPage)
    async def list_imports(request: Request, limit: int = Query(default=50, ge=1, le=100),
                           owner_id: str = Depends(owner)):
        try:
            return {"batches": await imports.list_batches(
                finance_owner_actor(UUID(owner_id)), limit=limit, guard=operation_guard(request, owner_id))}
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.get("/api/personal-finance/imports/{batch_ref}", response_model=FinanceImportBatchOut)
    async def get_import(batch_ref: UUID, request: Request, owner_id: str = Depends(owner)):
        try:
            return await imports.get_batch(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.get("/api/personal-finance/imports/{batch_ref}/rows", response_model=FinanceImportRowPage)
    async def import_rows(batch_ref: UUID, request: Request, status: str | None = None,
                          limit: int = Query(default=200, ge=1, le=500), offset: int = Query(default=0, ge=0),
                          owner_id: str = Depends(owner)):
        try:
            return await imports.list_rows(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, status=status,
                limit=limit, offset=offset, guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.get("/api/personal-finance/imports/{batch_ref}/review-plan", response_model=FinanceImportReviewPlan)
    async def import_review_plan(batch_ref: UUID, request: Request, owner_id: str = Depends(owner)):
        try:
            return await imports.review_plan(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.get("/api/personal-finance/imports/{batch_ref}/rows/{line_no}/matches",
             response_model=FinanceImportRowDetail)
    async def import_row_matches(batch_ref: UUID, line_no: int, request: Request,
                                 owner_id: str = Depends(owner)):
        try:
            return await imports.row_matches(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, line_no=line_no,
                guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.get("/api/personal-finance/imports/{batch_ref}/rows/{line_no}/source", response_model=FinanceSourceTextOut)
    async def import_row_source(batch_ref: UUID, line_no: int, request: Request, owner_id: str = Depends(owner)):
        try:
            text = await imports.row_source_text(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, line_no=line_no,
                guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None
        return FinanceSourceTextOut(text=text)

    @app.post("/api/personal-finance/imports/{batch_ref}/register/preview",
              response_model=FinanceImportRegisterPreviewOut)
    async def import_register_preview(batch_ref: UUID, body: FinanceImportPreview, request: Request,
                                      owner_id: str = Depends(owner)):
        try:
            return await imports.preview_register(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref,
                selections=[item.model_dump() for item in body.selections],
                guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.post("/api/personal-finance/imports/{batch_ref}/register", response_model=FinanceImportRegisterOut)
    async def import_register(batch_ref: UUID, body: FinanceImportRegister, request: Request,
                              response: Response, owner_id: str = Depends(owner)):
        try:
            result = await imports.register(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref,
                selections=[item.model_dump() for item in body.selections],
                confirmation_digest=body.confirmation_digest, owner_confirmed=body.owner_confirmed,
                idempotency_key=body.idempotency_key, guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None
        response.status_code = 200 if result["replayed"] else 201
        return result

    @app.post("/api/personal-finance/imports/{batch_ref}/rows/{line_no}/exclude",
              response_model=FinanceImportExcludeOut)
    async def import_exclude(batch_ref: UUID, line_no: int, body: FinanceImportExclude, request: Request,
                             owner_id: str = Depends(owner)):
        try:
            return await imports.exclude(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, line_no=line_no,
                reason=body.reason, idempotency_key=body.idempotency_key,
                guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.post("/api/personal-finance/imports/{batch_ref}/rows/{line_no}/receipt-link/preview",
              response_model=FinanceReceiptLinkPreviewOut)
    async def import_receipt_link_preview(batch_ref: UUID, line_no: int, body: FinanceReceiptLinkRequest,
                                          request: Request, owner_id: str = Depends(owner)):
        """登録済みの明細へレシートを足す確認値。金額・元の出典・台帳は変えない。"""

        try:
            return await imports.preview_receipt_link(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, line_no=line_no,
                receipt_candidate_ref=body.receipt_candidate_ref, guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.post("/api/personal-finance/imports/{batch_ref}/rows/{line_no}/receipt-link",
              response_model=FinanceReceiptLinkOut)
    async def import_receipt_link(batch_ref: UUID, line_no: int, body: FinanceReceiptLinkConfirm,
                                  request: Request, response: Response, owner_id: str = Depends(owner)):
        try:
            result = await imports.link_receipt(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, line_no=line_no,
                receipt_candidate_ref=body.receipt_candidate_ref, confirmation_digest=body.confirmed_digest,
                owner_confirmed=body.owner_confirmed, idempotency_key=body.idempotency_key,
                guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None
        response.status_code = 200 if result["replayed"] else 201
        return result

    @app.post("/api/personal-finance/imports/{batch_ref}/rows/{line_no}/receipt-unlink/preview",
              response_model=FinanceReceiptLinkPreviewOut)
    async def import_receipt_unlink_preview(batch_ref: UUID, line_no: int, body: FinanceReceiptLinkRequest,
                                            request: Request, owner_id: str = Depends(owner)):
        """結び付けたレシートを外す確認値。結び付けた行も出典の履歴も消さない。"""

        try:
            return await imports.preview_receipt_unlink(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, line_no=line_no,
                receipt_candidate_ref=body.receipt_candidate_ref, guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.post("/api/personal-finance/imports/{batch_ref}/rows/{line_no}/receipt-unlink",
              response_model=FinanceReceiptLinkOut)
    async def import_receipt_unlink(batch_ref: UUID, line_no: int, body: FinanceReceiptLinkConfirm,
                                    request: Request, response: Response, owner_id: str = Depends(owner)):
        try:
            result = await imports.unlink_receipt(
                finance_owner_actor(UUID(owner_id)), batch_ref=batch_ref, line_no=line_no,
                receipt_candidate_ref=body.receipt_candidate_ref, confirmation_digest=body.confirmed_digest,
                owner_confirmed=body.owner_confirmed, idempotency_key=body.idempotency_key,
                guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None
        response.status_code = 200 if result["replayed"] else 201
        return result

    @app.get("/api/personal-finance/entries/{row_ref}/sources", response_model=FinanceEntrySourcePage)
    async def entry_sources(row_ref: UUID, request: Request, owner_id: str = Depends(owner)):
        """確定行の出典（元の明細ファイルの行・結び付けたレシート）と照合理由を古い順に返す。"""

        try:
            return {"sources": await imports.describe_entry_sources(
                finance_owner_actor(UUID(owner_id)), row_ref=row_ref, guard=operation_guard(request, owner_id))}
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.post("/api/personal-finance/entries/{row_ref}/correction/preview",
              response_model=FinanceEntryCorrectionPreviewOut)
    async def entry_correction_preview(row_ref: UUID, body: FinanceEntryCorrectionRequest, request: Request,
                                       owner_id: str = Depends(owner)):
        """確定行の訂正後の内容と確認値。台帳は変えない。"""

        try:
            return await imports.preview_correction(
                finance_owner_actor(UUID(owner_id)), row_ref=row_ref,
                values=body.row.model_dump(exclude_unset=True), guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None

    @app.post("/api/personal-finance/entries/{row_ref}/correction", response_model=FinanceEntryCorrectionOut)
    async def entry_correction(row_ref: UUID, body: FinanceEntryCorrectionConfirm, request: Request,
                               response: Response, owner_id: str = Depends(owner)):
        try:
            result = await imports.correct_entry(
                finance_owner_actor(UUID(owner_id)), row_ref=row_ref,
                values=body.row.model_dump(exclude_unset=True), confirmed_digest=body.confirmed_digest,
                owner_confirmed=body.owner_confirmed, idempotency_key=body.idempotency_key,
                guard=operation_guard(request, owner_id))
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None
        response.status_code = 200 if result["replayed"] else 201
        return result

    @app.get("/api/personal-finance/entries/{row_ref}/source-text", response_model=FinanceSourceTextOut)
    async def entry_source_text(row_ref: UUID, request: Request, owner_id: str = Depends(owner)):
        """確定行の出典（明細 CSV の行）。保存した bytes の SHA-256 が一致したときだけ返す。"""

        actor = finance_owner_actor(UUID(owner_id))
        guard = operation_guard(request, owner_id)
        try:
            # 訂正で行が増えても、最初の明細 CSV を返す。追加出典は元の出典を消さない。
            sources = await imports.trace_entry_sources(actor, row_ref=row_ref, guard=guard)
            csv_source = next((item for item in sources if (item.get("locator") or {}).get("kind") == "csv_line"), None)
            if csv_source is None:
                raise FinanceNotFound("source_text_unavailable")
            text = await imports.source_text(actor, source=FinanceSource.from_mapping(csv_source), guard=guard)
        except FinanceContractError as exc:
            raise _import_http_error(exc) from None
        return FinanceSourceTextOut(text=text)

    @app.post("/api/personal-finance/entries/preview", response_model=FinanceEntryPreviewResponse)
    async def preview_entry(body: FinanceEntryPreviewRequest, request: Request, owner_id: str = Depends(owner)):
        guard = operation_guard(request, owner_id)
        try:
            parsed_row = FinanceRow.from_mapping(body.row)
            parsed_source = None if body.source is None else FinanceSource.from_mapping(body.source)
            await guard()
            return FinanceEntryPreviewResponse(
                row=parsed_row.to_canonical(),
                source=None if parsed_source is None else parsed_source.to_canonical(),
                confirmed_digest=compute_confirmed_digest(
                    owner_user_id=UUID(owner_id), row=parsed_row, source=parsed_source
                ),
            )
        except (FinanceActorNotAllowed, FinanceContractError) as exc:
            raise _finance_http_error(exc) from None

    @app.get("/api/personal-finance/entries", response_model=FinanceEntryPage)
    async def list_entries(
        request: Request,
        limit: int = Query(default=1000, ge=1, le=1000),
        owner_id: str = Depends(owner),
    ):
        try:
            rows = await entries.list_confirmed_entries(
                finance_owner_actor(UUID(owner_id)), limit=limit,
                guard=operation_guard(request, owner_id),
            )
            return FinanceEntryPage(entries=[_entry_out(row) for row in rows])
        except FinanceContractError as exc:
            raise _finance_http_error(exc) from None

    @app.post("/api/personal-finance/entries", response_model=FinanceEntryWriteResponse, status_code=201)
    async def add_entry(
        body: FinanceEntryCreate,
        request: Request,
        response: Response,
        owner_id: str = Depends(owner),
    ):
        try:
            view = await entries.append_confirmed_entry(
                finance_owner_actor(UUID(owner_id)), row=body.row, source=body.source,
                confirmed_digest=body.confirmed_digest, owner_confirmed=body.owner_confirmed,
                idempotency_key=body.idempotency_key, guard=operation_guard(request, owner_id),
            )
        except FinanceContractError as exc:
            raise _finance_http_error(exc) from None
        response.status_code = 200 if view.replayed else 201
        return FinanceEntryWriteResponse(entry=_entry_out(view), replayed=view.replayed)

    @app.get("/api/personal-finance/datasets", response_model=FinanceDatasetPage)
    async def list_datasets(
        request: Request,
        limit: int = Query(default=50, ge=1, le=100),
        owner_id: str = Depends(owner),
    ):
        try:
            found = await datasets.list_datasets(
                owner_user_id=UUID(owner_id), limit=limit,
                guard=operation_guard(request, owner_id),
            )
            return FinanceDatasetPage(datasets=[_dataset_out(item) for item in found])
        except FinanceContractError as exc:
            raise _finance_http_error(exc) from None

    @app.post("/api/personal-finance/datasets/accept", response_model=FinanceDatasetOut, status_code=201)
    async def accept_dataset(
        body: FinanceDatasetAccept,
        request: Request,
        response: Response,
        owner_id: str = Depends(owner),
    ):
        try:
            accepted = await datasets.accept_dataset(
                finance_owner_actor(UUID(owner_id)), row_refs=body.row_refs,
                owner_confirmed=body.owner_confirmed, idempotency_key=body.idempotency_key,
                guard=operation_guard(request, owner_id),
            )
        except FinanceContractError as exc:
            raise _finance_http_error(exc) from None
        response.status_code = 200 if accepted.replayed else 201
        return _dataset_out(accepted)

    @app.get("/api/personal-finance/datasets/{dataset_ref}/summary", response_model=FinanceSummaryResponse)
    async def dataset_summary(
        dataset_ref: UUID,
        request: Request,
        month: str = Query(pattern=r"^[0-9]{4}-(?:0[1-9]|1[0-2])$"),
        owner_id: str = Depends(owner),
    ):
        guard = operation_guard(request, owner_id)
        try:
            snapshot = await datasets.load_snapshot(
                owner_user_id=UUID(owner_id), dataset_ref=dataset_ref, guard=guard
            )
            await guard()
            return summarize_finance_snapshot(
                snapshot,
                owner_user_id=UUID(owner_id),
                accepted_dataset_ref=dataset_ref,
                month=month,
            )
        except FinanceContractError as exc:
            raise _finance_http_error(exc) from None
        except PermissionError:
            raise HTTPException(404, "dataset_not_found") from None
        except FinanceSummaryOverflowError:
            raise HTTPException(422, "finance_summary_overflow") from None
        except ValueError:
            raise HTTPException(422, "finance_summary_invalid") from None

    @app.get("/api/personal-finance/receipts/sources", response_model=list[ReceiptSourceOut])
    async def receipt_sources(request: Request, owner_id: str = Depends(owner)):
        session = None
        try:
            session, resolver = await open_resolver(owner_id)
            return await receipts.list_sources(
                owner_user_id=UUID(owner_id), resolver=resolver,
                guard=operation_guard(request, owner_id),
            )
        except Exception as exc:
            from ...services.personal_ledger_service import LedgerError
            if isinstance(exc, LedgerError):
                raise _receipt_http_error(exc) from None
            raise
        finally:
            await close_session(session)

    @app.get("/api/personal-finance/receipts/candidates", response_model=list[ReceiptCandidateOut])
    async def receipt_candidates(
        request: Request,
        source_ref: UUID | None = None,
        limit: int = Query(default=50, ge=1, le=50),
        owner_id: str = Depends(owner),
    ):
        try:
            return await receipts.list_candidates(
                owner_user_id=UUID(owner_id), source_ref=source_ref, limit=limit,
                guard=operation_guard(request, owner_id),
            )
        except Exception as exc:
            from ...services.personal_ledger_service import LedgerError
            if isinstance(exc, LedgerError):
                raise _receipt_http_error(exc) from None
            raise

    @app.post("/api/personal-finance/receipts/candidates", response_model=ReceiptCandidateProposalOut)
    async def propose_receipt_candidate(
        body: ReceiptCandidateProposal,
        request: Request,
        owner_id: str = Depends(owner),
    ):
        owner_uuid = UUID(owner_id)
        session_id = str(uuid4())
        token = set_turn_context(user_id=str(owner_uuid), session_id=session_id)
        session = None
        try:
            session, resolver = await open_resolver(owner_id)
            provider = receipt_runtime_provider or getattr(server, "personal_finance_receipt_runtime_provider", None)
            route: ReceiptProcessorRoute | None = None
            processor: ReceiptTextProcessor | None = None
            if callable(provider):
                runtime = provider(owner_uuid, session_id)
                if inspect.isawaitable(runtime):
                    runtime = await runtime
                if isinstance(runtime, tuple) and len(runtime) == 2:
                    route, processor = runtime
                elif isinstance(runtime, dict):
                    route, processor = runtime.get("route"), runtime.get("processor")
            return await receipts.propose_from_attachment(
                owner_user_id=owner_uuid, resolver=resolver,
                source_ref=body.source_ref, expected_sha256=body.source_sha256,
                idempotency_key=body.idempotency_key, route=route, processor=processor,
                guard=operation_guard(request, owner_id),
            )
        except Exception as exc:
            from ...services.personal_ledger_service import LedgerError
            if isinstance(exc, (LedgerError, FinanceAttachmentSourceError)):
                raise _receipt_http_error(exc) from None
            raise
        finally:
            await close_session(session)
            reset_turn_context(token)

    @app.get("/api/personal-finance/receipts/candidates/{candidate_ref}", response_model=ReceiptCandidateOut)
    async def get_receipt_candidate(
        candidate_ref: UUID, request: Request, owner_id: str = Depends(owner)
    ):
        try:
            return await receipts.get_candidate(
                owner_user_id=UUID(owner_id), candidate_ref=candidate_ref,
                guard=operation_guard(request, owner_id),
            )
        except Exception as exc:
            from ...services.personal_ledger_service import LedgerError
            if isinstance(exc, LedgerError):
                raise _receipt_http_error(exc) from None
            raise

    @app.get("/api/personal-finance/receipts/candidates/{candidate_ref}/preview", response_model=ReceiptSourcePreviewOut)
    async def receipt_candidate_preview(
        candidate_ref: UUID, request: Request, owner_id: str = Depends(owner)
    ):
        try:
            view = await receipts.get_candidate(
                owner_user_id=UUID(owner_id), candidate_ref=candidate_ref,
                guard=operation_guard(request, owner_id),
            )
        except Exception as exc:
            from ...services.personal_ledger_service import LedgerError
            if isinstance(exc, LedgerError):
                raise _receipt_http_error(exc) from None
            raise
        source = view["source"]
        evidence = []
        for item in view.get("fields", {}).values():
            span = item.get("span") if isinstance(item, dict) else None
            if isinstance(span, dict) and type(span.get("start")) is int and type(span.get("end")) is int:
                evidence.append({
                    "source_ref": source["source_ref"],
                    "source_sha256": source["source_sha256"],
                    "page": None,
                    "span_start": span["start"],
                    "span_end": span["end"],
                })
        return {"text": view["source_text"], "evidence": evidence[:20]}

    @app.post("/api/personal-finance/receipts/candidates/{candidate_ref}/confirmation-preview", response_model=ReceiptConfirmationPreviewOut)
    async def preview_receipt_confirmation(
        candidate_ref: UUID,
        body: ReceiptConfirmationPreview,
        request: Request,
        owner_id: str = Depends(owner),
    ):
        session = None
        try:
            session, resolver = await open_resolver(owner_id)
            return await receipts.preview_confirmation(
                owner_user_id=UUID(owner_id), resolver=resolver, candidate_ref=candidate_ref,
                revision=body.revision, candidate_digest=body.candidate_digest,
                row=body.row, guard=operation_guard(request, owner_id),
            )
        except Exception as exc:
            from ...services.personal_ledger_service import LedgerError
            if isinstance(exc, (LedgerError, FinanceAttachmentSourceError)):
                raise _receipt_http_error(exc) from None
            raise
        finally:
            await close_session(session)

    @app.post("/api/personal-finance/receipts/candidates/{candidate_ref}/confirm", response_model=ReceiptCandidateAcceptanceOut)
    async def confirm_receipt_candidate(
        candidate_ref: UUID,
        body: ReceiptCandidateConfirmation,
        request: Request,
        response: Response,
        owner_id: str = Depends(owner),
    ):
        session = None
        try:
            session, resolver = await open_resolver(owner_id)
            result = await receipts.confirm_candidate(
                owner_user_id=UUID(owner_id), resolver=resolver, candidate_ref=candidate_ref,
                revision=body.revision, candidate_digest=body.candidate_digest,
                row=body.row, confirmed_digest=body.confirmed_digest,
                duplicate_confirmed=body.duplicate_confirmed,
                owner_confirmed=body.owner_confirmed,
                idempotency_key=body.idempotency_key,
                guard=operation_guard(request, owner_id),
            )
            response.status_code = 200 if result["replayed"] else 201
            return result
        except Exception as exc:
            from ...services.personal_ledger_service import LedgerError
            if isinstance(exc, (LedgerError, FinanceAttachmentSourceError, FinanceContractError)):
                raise _receipt_http_error(exc) from None
            raise
        finally:
            await close_session(session)
