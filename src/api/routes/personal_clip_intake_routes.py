"""クリップ取り込みの受付記録・訂正・人物・横断検索の本人専用API。

owner は常にサーバー側で解決した本人の対話的セッションの user id を使う。
Web の署名済みセッション、Native Mobile の対話的 access JWT、および
AoiTalk_Plugin が /api/auth/login で取得した認証済みセッション Cookie を許可し、
未認証・他ユーザー・cross-site CSRF・エージェント主体・Enterprise 版は拒否する。
この経路は本人の個人利用なので、ローカル限定もマスキングも適用しない。
"""

from __future__ import annotations

import mimetypes
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from src.api.operations import Application, Depends, Query

from ...features import Features
from ...memory.models.personal_clip_intake import PersonalClipIntakeRecord
from ...services.outbound_privacy_service import direct_outbound_scope
from ...services.personal_clip_intake import ledger, people_service
from ...services.personal_clip_intake.classifier import IntakeItem
from ...services.personal_clip_intake.router import ROUTE_ALIASES, IntakeError, IntakeService
from ...services.personal_clip_intake.search_bridge import cross_search, match_score, query_terms
from .personal_finance_routes import require_personal_owner

_PREFIX = ledger.API_PREFIX
_MAX_FILES = 32
_MAX_FILE_BYTES = 100 * 1024 * 1024
_MAX_TEXT_CHARS = 200_000
# 台帳の本文は暗号化しているため、語句の絞り込みは新しい順にこの件数までを読む。
_SCAN_LIMIT = 2000
_NOTE_LIMIT = 500
# 同一オリジンで inline 表示を許可する安全なメディア型のみ（SVG/HTML等は常に attachment）。
_SAFE_INLINE_MIMES = frozenset({
    "image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/avif",
    "video/mp4", "video/webm", "video/quicktime",
    "audio/mpeg", "audio/wav", "audio/ogg", "audio/mp4", "audio/webm", "audio/flac",
    "application/pdf", "text/plain",
})
_STRIP_COOKIE_AUTH_HEADERS = frozenset({
    b"cookie",
    b"authorization",
    b"x-internal-auth",
    b"x-forwarded-for",
    b"x-forwarded-host",
    b"x-forwarded-proto",
    b"x-agent-id",
    b"x-aoitalk-agent-id",
})
_HUMAN_ACTOR_TYPES = frozenset({"", "human", "user"})


async def require_clip_intake_owner(server, request: Request) -> str:
    """ClipIntake 用の本人認証ゲート。

    - Enterprise 版は常に 404
    - 変更系メソッドの cross-site リクエストは 403
    - Authorization ヘッダまたは next_cookie_name がある場合は既存の require_personal_owner に委譲
    - /api/auth/login が発行する署名済みセッション Cookie（server.cookie_name）のみがある場合は
      内部認証・代理ヘッダを剥離したクリーンな Request で本人セッションと人間主体を厳格検証する
    """

    if Features.is_enterprise():
        raise HTTPException(status_code=404, detail="Not Found")

    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and (
        request.headers.get("sec-fetch-site", "").strip().lower() == "cross-site"
    ):
        raise HTTPException(status_code=403, detail="same_origin_required")

    auth_header = request.headers.get("authorization", "").strip()
    next_cookie_name = str(getattr(server, "next_cookie_name", "") or "")
    legacy_cookie_name = str(getattr(server, "cookie_name", "") or "")
    has_next_cookie = bool(next_cookie_name and request.cookies.get(next_cookie_name))
    legacy_token = str(request.cookies.get(legacy_cookie_name) or "").strip() if legacy_cookie_name else ""

    if auth_header or has_next_cookie or not legacy_token:
        return await require_personal_owner(server, request)

    # /api/auth/login 経由のセッション Cookie（AoiTalk_Plugin 等）を単独で検証する。
    clean_headers = [
        (k, v)
        for k, v in request.scope.get("headers", ())
        if k.lower() not in _STRIP_COOKIE_AUTH_HEADERS
    ]
    clean_headers.append((b"cookie", f"{legacy_cookie_name}={legacy_token}".encode("latin-1")))
    clean_scope = dict(request.scope)
    clean_scope["headers"] = clean_headers
    clean_request = Request(clean_scope)

    username = server._get_username_from_request(clean_request, raise_on_db_error=True)
    if not username:
        raise HTTPException(status_code=401, detail="有効なログインセッションが必要です")
    user = await server._get_user_info_from_request(clean_request, raise_on_db_error=True)
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="有効なログインセッションが必要です")
    if user.get("_authority_source") != "web_session":
        raise HTTPException(status_code=401, detail="署名済みログインセッションが必要です")
    if user.get("is_agent"):
        raise HTTPException(status_code=403, detail="agent_principal_forbidden")
    actor_type = str(user.get("actor_type") or "").strip().lower()
    principal_kind = str(user.get("principal_kind") or "").strip().lower()
    if actor_type not in _HUMAN_ACTOR_TYPES or principal_kind not in _HUMAN_ACTOR_TYPES:
        raise HTTPException(status_code=403, detail="agent_principal_forbidden")

    try:
        owner_id = str(UUID(str(user["id"])))
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="ユーザーIDが不正です") from exc

    claimed_owner = request.headers.get("x-aoitalk-personal-owner", "").strip()
    if claimed_owner and claimed_owner != owner_id:
        raise HTTPException(status_code=403, detail="personal_owner_mismatch")

    return owner_id


class CorrectRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    route_kind: str = ""
    target_route: str = ""
    destination: str = ""
    sub_kind: str = ""
    note: str = Field(default="", max_length=4000)
    receipt: dict[str, Any] | None = None
    person: dict[str, Any] | None = None
    person_action: str = ""
    person_id: UUID | None = None
    duplicate_confirmed: bool = False


class RetryRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    quality: Literal["auto", "high"] = "high"
    note: str = Field(default="", max_length=4000)


class AoidotsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    note: str = Field(default="", max_length=4000)


class CreateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int | None = Field(default=None, ge=0)
    candidate_index: int | None = Field(default=None, ge=0)
    project_id: str = ""


def _text_item(text: str) -> IntakeItem:
    return IntakeItem(text.encode("utf-8"), filename="", mime="text/plain", kind="text")


async def _read_submission(request: Request) -> tuple[list[IntakeItem], str]:
    """multipart（添付と本文）とJSON（本文のみ）の両方を受ける。"""

    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type == "application/json":
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(400, "JSONが不正です") from None
        if not isinstance(payload, dict):
            raise HTTPException(400, "JSONはオブジェクトで指定してください")
        text = str(payload.get("text") or payload.get("source_text") or payload.get("source") or "").strip()
        label = str(payload.get("source_label") or "api")
        if len(text) > _MAX_TEXT_CHARS:
            raise HTTPException(413, "本文が長すぎます")
        return ([_text_item(text)] if text else []), label
    if media_type != "multipart/form-data":
        raise HTTPException(415, "multipart/form-data か application/json で送ってください")
    form = await request.form()
    text = str(form.get("text") or form.get("source_text") or form.get("source") or "").strip()
    note = str(form.get("note") or "").strip()
    label = str(form.get("source_label") or "api")
    if len(text) > _MAX_TEXT_CHARS:
        raise HTTPException(413, "本文が長すぎます")
    uploads = [value for key in ("files", "file") for value in form.getlist(key) if hasattr(value, "read")]
    if len(uploads) > _MAX_FILES:
        raise HTTPException(413, f"添付は{_MAX_FILES}件までです")
    as_note = bool(text) and bool(uploads) and len(text) <= _NOTE_LIMIT and not ledger.urls_in(text)
    merged_note = "\n".join(part for part in (text if as_note else "", note) if part)
    items = [_text_item(text)] if text and not as_note else []
    for upload in uploads:
        data = await upload.read(_MAX_FILE_BYTES + 1)
        if len(data) > _MAX_FILE_BYTES:
            raise HTTPException(413, "添付ファイルが大きすぎます")
        if not data:
            raise HTTPException(400, "空のファイルは取り込めません")
        filename = str(upload.filename or "upload")[:255]
        mime = str(upload.content_type or "") or mimetypes.guess_type(filename)[0] or ""
        items.append(IntakeItem(data, filename=filename, mime=mime, note=merged_note))
    return items, label


def register_personal_clip_intake_routes(app: Application, server, *, service: IntakeService) -> None:
    async def owner(request: Request, response: Response) -> UUID:
        response.headers["Cache-Control"] = "private, no-store"
        owner_id = await require_clip_intake_owner(server, request)
        return UUID(owner_id)

    async def open_session():
        return await server._db_manager.get_session()

    async def require_record(session: Any, owner_id: UUID, record_id: UUID) -> PersonalClipIntakeRecord:
        record = await ledger.get_record(session, owner_id, record_id)
        if record is None:
            raise HTTPException(404, "受付記録が見つかりません")
        return record

    @app.post(f"{_PREFIX}/ingest")
    async def ingest(request: Request, owner_id: UUID = Depends(owner)):
        items, label = await _read_submission(request)
        if not items:
            raise HTTPException(400, "取り込む情報または添付ファイルが必要です")
        with direct_outbound_scope():
            batch = await service.ingest_items(owner_id, items, source_label=label)
        records = batch.records
        return {"records": records, "record": records[0]}

    @app.get(f"{_PREFIX}/records")
    async def list_records(
        status: str = "",
        route_kind: str = "",
        q: str = "",
        limit: int = Query(default=50, ge=1, le=500),
        owner_id: UUID = Depends(owner),
    ):
        owned = PersonalClipIntakeRecord.owner_user_id == owner_id
        duplicated = PersonalClipIntakeRecord.duplicate_count > 0
        statement = select(PersonalClipIntakeRecord).where(owned)
        if status == "duplicate":
            statement = statement.where(duplicated)
        elif status:
            statement = statement.where(PersonalClipIntakeRecord.status == status)
        if route_kind:
            statement = statement.where(
                PersonalClipIntakeRecord.route_kind == ROUTE_ALIASES.get(route_kind, route_kind)
            )
        terms = query_terms(q)
        statement = statement.order_by(PersonalClipIntakeRecord.created_at.desc())
        statement = statement.limit(_SCAN_LIMIT if terms else limit)
        session = await open_session()
        try:
            rows = list(await session.scalars(statement))
            if terms:
                rows = [
                    row for row in rows
                    if match_score(terms, row.destination_label, row.original_filename,
                                   row.source_text, row.extracted_text)
                ][:limit]
            counts = dict.fromkeys(("needs_review", "routed", "duplicate", "corrected", "failed"), 0)
            grouped = await session.execute(
                select(PersonalClipIntakeRecord.status, func.count())
                .where(owned)
                .group_by(PersonalClipIntakeRecord.status)
            )
            for name, total in grouped:
                if name in counts:
                    counts[name] = int(total)
            counts["duplicate"] = int(
                await session.scalar(
                    select(func.count()).select_from(PersonalClipIntakeRecord).where(owned, duplicated)
                ) or 0
            )
            return {"records": [ledger.serialize(row) for row in rows], "counts": counts}
        finally:
            await session.close()

    @app.get(f"{_PREFIX}/records/{{record_id}}")
    async def read_record(record_id: UUID, owner_id: UUID = Depends(owner)):
        session = await open_session()
        try:
            return {"record": ledger.serialize(await require_record(session, owner_id, record_id))}
        finally:
            await session.close()

    @app.get(f"{_PREFIX}/records/{{record_id}}/original")
    async def read_original(record_id: UUID, owner_id: UUID = Depends(owner)):
        session = await open_session()
        try:
            record = await require_record(session, owner_id, record_id)
            try:
                data = ledger.read_original(record)
            except OSError:
                raise HTTPException(410, "原本を読み出せません") from None
            mime = record.original_mime or "application/octet-stream"
            filename = record.original_filename or f"{record.original_sha256[:16]}.txt"
        finally:
            await session.close()
        # 取り込んだHTMLやSVGを同一オリジンで実行させない。
        base_mime = mime.split(";", 1)[0].strip().lower()
        inline = base_mime in _SAFE_INLINE_MIMES
        media_type = "text/plain; charset=utf-8" if base_mime == "text/plain" else (
            base_mime if inline else "application/octet-stream"
        )
        disposition = "inline" if inline else "attachment"
        return Response(
            data,
            media_type=media_type,
            headers={
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}",
                "Content-Security-Policy": "sandbox; default-src 'none'",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )

    @app.get(f"{_PREFIX}/targets")
    async def list_targets(owner_id: UUID = Depends(owner)):
        return await service.list_targets(owner_id)

    @app.post(f"{_PREFIX}/records/{{record_id}}/retry")
    async def retry_record(
        record_id: UUID,
        body: RetryRequest | None = None,
        owner_id: UUID = Depends(owner),
    ):
        req = body or RetryRequest()
        try:
            with direct_outbound_scope():
                record = await service.retry(
                    owner_id,
                    record_id,
                    quality=req.quality,
                    note=req.note,
                )
        except IntakeError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        return {"record": record}

    @app.post(f"{_PREFIX}/records/{{record_id}}/aoidots-request")
    async def request_aoidots(
        record_id: UUID,
        body: AoidotsRequest | None = None,
        owner_id: UUID = Depends(owner),
    ):
        """要確認の複雑な例外をAoiDotsへ引き継ぎ、同じ受付IDでは1件だけ紐付ける。"""

        note = (body.note if body else "").strip()
        session = await open_session()
        try:
            record = await require_record(session, owner_id, record_id)
            payload = ledger.serialize(record)
        finally:
            await session.close()
        existing = str(payload.get("aoidots_chat_id") or "").strip()
        if existing:
            return {"record": payload, "chat_id": existing, "already_requested": True}
        guide = payload.get("review_explanation") or {}
        destination = str(payload.get("destination_label") or "").strip()
        lines = [
            "クリップ取り込みで要確認になった項目の対応をお願いします。",
            "",
            f"受付ID: {payload['id']}",
            f"失敗した工程: {guide.get('stage') or '処理工程'}",
            f"理由: {guide.get('cause') or payload.get('reason') or '自動処理を完了できませんでした'}",
            f"現在の状態: {guide.get('state') or '原本は受付台帳に保存済みです。'}",
            f"候補の保存先: {destination or '未確定'}",
            f"原本への参照: {payload.get('original_url') or ''}",
            "原本は受付台帳に保存済みです。保存先が確定するまで、依頼済みを保存完了として扱わないでください。",
            "再処理する場合は、記録IDを使って再試行し、結果の保存先を確認してください。",
        ]
        if note:
            lines += ["", f"追加の指示: {note[:4000]}"]
        try:
            from ...api.schemas.chats import ChatStart
            from ...services.chats import owner as chat_owner

            with direct_outbound_scope():
                chat = await chat_owner.start(
                    server, owner_id,
                    ChatStart(
                        text="\n".join(lines),
                        client_message_id=f"clip-intake-{record_id}",
                        title="クリップ要確認の対応",
                    ),
                )
        except LookupError as exc:
            raise HTTPException(404, str(exc) or "依頼先が見つかりません") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc) or "AoiDotsに依頼できませんでした") from exc
        chat_id = str(getattr(chat, "id", "") or "")
        if not chat_id:
            raise HTTPException(409, "AoiDotsの依頼を作成できませんでした")
        updated = await service.link_aoidots(owner_id, record_id, chat_id)
        return {"record": updated, "chat_id": chat_id, "already_requested": False}

    @app.post(f"{_PREFIX}/records/{{record_id}}/correct")
    async def correct(record_id: UUID, body: CorrectRequest, owner_id: UUID = Depends(owner)):
        try:
            with direct_outbound_scope():
                record = await service.correct(
                    owner_id, record_id,
                    route_kind=body.route_kind or body.target_route or body.destination,
                    sub_kind=body.sub_kind, note=body.note, receipt=body.receipt, person=body.person,
                    person_action=body.person_action, person_id=body.person_id,
                    duplicate_confirmed=body.duplicate_confirmed,
                )
        except IntakeError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        return {"record": record}

    @app.post(f"{_PREFIX}/records/{{record_id}}/create-task")
    async def create_task(record_id: UUID, body: CreateTaskRequest, owner_id: UUID = Depends(owner)):
        try:
            record, task_id = await service.create_task(
                owner_id, record_id, index=(body.candidate_index if body.candidate_index is not None else (body.index or 0)), project_id=body.project_id
            )
        except IntakeError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        return {"record": record, "task_id": task_id}

    @app.get(f"{_PREFIX}/people")
    async def people(
        q: str = "",
        limit: int = Query(default=200, ge=1, le=2000),
        owner_id: UUID = Depends(owner),
    ):
        terms = query_terms(q)
        session = await open_session()
        try:
            summaries = [
                people_service.person_summary(entity)
                for entity in await people_service.list_people(session, owner_id)
            ]
        finally:
            await session.close()
        if terms:
            summaries = [
                person for person in summaries
                if match_score(
                    terms,
                    person["name"],
                    person["company"],
                    person["relation"],
                    person.get("summary", ""),
                    *(person.get("channels") or []),
                    *(note.get("text") or note.get("memo") for note in person["notes"]),
                )
            ]
        return {"people": summaries[:limit]}

    @app.get(f"{_PREFIX}/search")
    async def search(
        q: str = Query(min_length=1, max_length=500),
        limit: int = Query(default=20, ge=1, le=100),
        owner_id: UUID = Depends(owner),
    ):
        with direct_outbound_scope():
            out = await cross_search(open_session, owner_id, q, limit=limit)
            if isinstance(out, dict) and "items" not in out:
                out = {**out, "items": out.get("results", [])}
            return out
