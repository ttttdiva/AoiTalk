"""Admin surface for Grok Bot Chat dead letters.

A dead letter is a recovered Grok reply fragment that could not be placed in
its owner's Chat.  An administrator can list their own dead letters, re-recover
them (stored receipt text is placed again, idempotently, into the same owner's
Chat; Grok is never contacted) or dismiss them with a recorded note.  The list
takes the same filters as a dismissal, so the GET previews exactly the rows one
dismissal resolves.  Every
route is confined to the requesting administrator's own owner id, so no
request reads or moves another owner's fragments.  These routes are operator
tooling and stay out of the shared OpenAPI contract, so neither Web nor Mobile
types change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.api.operations import Depends, Application, Query
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from pydantic import BaseModel, ConfigDict, Field

# edition:personal begin personal-ai
from ...services.grok_bot_chat_service import (
    DEAD_LETTER_NOTE_MAX_CHARS,
    GrokBotChatUnavailable,
    UNDELIVERABLE_REASONS,
)
# edition:personal end personal-ai
from ..router_helpers import cookie_auth_dependency

if TYPE_CHECKING:
    from ..server import WebChatServer

_ID = Field(default=None, min_length=1, max_length=200)
_DIGEST = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class DeadLetterRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_id: str | None = _ID
    operation_id: str | None = _ID


class DeadLetterDismissRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=DEAD_LETTER_NOTE_MAX_CHARS)
    chat_id: str | None = _ID
    operation_id: str | None = _ID
    fragment_sha256: str | None = _DIGEST
    reason: str | None = Field(default=None, max_length=64)


def _unavailable(error: GrokBotChatUnavailable) -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={
            # edition:personal begin personal-ai
            "code": "grok_bot_unavailable",
            # edition:personal end personal-ai
            "reason": error.code,
        },
    )


def register_grok_dead_letter_routes(app: Application, server: "WebChatServer") -> None:
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)

    async def require_admin_owner(request: Request, _: None = Depends(require_auth)) -> str:
        if not await server._is_admin_user(request):
            raise HTTPException(status_code=403, detail="Admin only")
        user = await server._get_user_info_from_request(request)
        owner_id = str((user or {}).get("id") or "")
        if not owner_id:
            raise HTTPException(status_code=401, detail="Authentication required")
        return owner_id

    @app.get("/api/grok-bot/dead-letters", include_in_schema=False)
    async def list_dead_letters(
        response: Response,
        chat_id: str | None = Query(default=None, min_length=1, max_length=200),
        operation_id: str | None = Query(default=None, min_length=1, max_length=200),
        reason: str | None = Query(default=None, max_length=64),
        include_resolved: bool = Query(default=False),
        owner_id: str = Depends(require_admin_owner),
    ) -> dict[str, Any]:
        # edition:personal begin personal-ai
        from ...services.grok_bot_chat_recovery import list_grok_dead_letters
        # edition:personal end personal-ai

        if reason is not None and reason not in UNDELIVERABLE_REASONS:
            raise HTTPException(status_code=422, detail={"code": "dead_letter_reason_invalid"})
        response.headers["Cache-Control"] = "no-store"
        try:
            letters = await list_grok_dead_letters(
                server.config, owner_id=owner_id, chat_id=chat_id,
                include_resolved=include_resolved, operation_id=operation_id, reason=reason,
            )
        except GrokBotChatUnavailable as error:
            raise _unavailable(error) from None
        return {
            "dead_letters": letters,
            "open": sum(1 for letter in letters if letter["resolved_at"] is None),
        }

    @app.post("/api/grok-bot/dead-letters/retry", include_in_schema=False)
    async def retry_dead_letters(
        body: DeadLetterRetryRequest,
        owner_id: str = Depends(require_admin_owner),
    ) -> dict[str, Any]:
        from ...memory.conversation_repository import ConversationRepository
        # edition:personal begin personal-ai
        from ...services.grok_bot_chat_recovery import retry_grok_dead_letters
        # edition:personal end personal-ai

        try:
            return await retry_grok_dead_letters(
                server.config, owner_id=owner_id, repository=ConversationRepository(),
                chat_id=body.chat_id, operation_id=body.operation_id,
            )
        except GrokBotChatUnavailable as error:
            raise _unavailable(error) from None

    @app.post("/api/grok-bot/dead-letters/dismiss", include_in_schema=False)
    async def dismiss_dead_letters(
        body: DeadLetterDismissRequest,
        owner_id: str = Depends(require_admin_owner),
    ) -> dict[str, Any]:
        # edition:personal begin personal-ai
        from ...services.grok_bot_chat_recovery import dismiss_grok_dead_letters
        # edition:personal end personal-ai

        if body.reason is not None and body.reason not in UNDELIVERABLE_REASONS:
            raise HTTPException(status_code=422, detail={"code": "dead_letter_reason_invalid"})
        if not " ".join(body.note.split()):
            raise HTTPException(status_code=422, detail={"code": "dead_letter_note_required"})
        try:
            return await dismiss_grok_dead_letters(
                server.config, owner_id=owner_id, note=body.note, chat_id=body.chat_id,
                operation_id=body.operation_id, fragment_sha256=body.fragment_sha256,
                reason=body.reason,
            )
        except GrokBotChatUnavailable as error:
            raise _unavailable(error) from None
