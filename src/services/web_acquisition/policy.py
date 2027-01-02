from .models import AcquisitionError, FailureReason

# Only backend-local failures may try the single configured alternative.
# Denials (policy, authority, SSRF, 401/403, robots, budget, deadline) never do.
_FALLBACK = frozenset({FailureReason.TIMEOUT, FailureReason.CONNECTION_RESET,
    FailureReason.HTTP_5XX, FailureReason.BACKEND_CRASH, FailureReason.PARSE_ERROR,
    FailureReason.UNSUPPORTED_FORMAT, FailureReason.EMPTY_BODY,
    FailureReason.BACKEND_UNAVAILABLE, FailureReason.LOW_QUALITY})

def may_fallback(reason: FailureReason) -> bool:
    return reason in _FALLBACK


def status_failure(status_code: int) -> FailureReason | None:
    """Classify an HTTP status; ``None`` means a usable response."""
    code = int(status_code)
    if code < 400:
        return None
    return {401: FailureReason.HTTP_401, 403: FailureReason.HTTP_403,
            404: FailureReason.HTTP_404, 410: FailureReason.HTTP_410,
            429: FailureReason.HTTP_429}.get(
        code, FailureReason.HTTP_5XX if code >= 500 else FailureReason.HTTP_4XX)


def classify_failure(exc: BaseException) -> FailureReason:
    """Map an exception raised on the acquisition path to a failure reason."""
    import asyncio
    reason = getattr(exc, "reason", None)
    if isinstance(reason, FailureReason):
        return reason
    if isinstance(exc, asyncio.CancelledError):
        return FailureReason.CANCELLED
    message = str(exc)
    if isinstance(exc, TimeoutError):
        return FailureReason.DEADLINE_EXCEEDED if "deadline" in message else FailureReason.TIMEOUT
    if isinstance(exc, PermissionError):
        return FailureReason.AUTHORITY_REVOKED if "authority" in message else FailureReason.POLICY_DENIED
    try:
        from src.services.outbound_privacy_service import ExternalProviderBlocked
        if isinstance(exc, ExternalProviderBlocked):
            return FailureReason.POLICY_DENIED
    except Exception:  # pragma: no cover - import guard only
        pass
    if isinstance(exc, ConnectionResetError):
        return FailureReason.CONNECTION_RESET
    lowered = message.lower()
    if "ssrf_blocked" in lowered or any(marker in message for marker in (
            "プライベートまたは予約済み", "ローカルアドレス", "公開IPアドレス", "URLの認証情報",
            "http/httpsの公開URL")):
        return FailureReason.SSRF_BLOCKED
    if "policy_denied" in lowered:
        return FailureReason.POLICY_DENIED
    if "budget exceeded" in lowered:
        return FailureReason.BUDGET_EXCEEDED
    if "サイズ上限" in message or "size cap" in lowered:
        return FailureReason.SIZE_CAP_EXCEEDED
    if "ホスト名を解決できません" in message or isinstance(exc, OSError):
        return FailureReason.NETWORK_ERROR
    try:
        import httpx
        if isinstance(exc, httpx.TimeoutException):
            return FailureReason.TIMEOUT
        if isinstance(exc, httpx.TransportError):
            return FailureReason.NETWORK_ERROR
    except Exception:  # pragma: no cover
        pass
    return FailureReason.UNKNOWN

def check_unattended(context, *, screenshot=False):
    from src.services.turn_context import get_turn_context
    current = get_turn_context()
    # Server-issued Job and strict Project scopes cannot be downgraded by the
    # acquisition request's execution_kind field.
    restricted = (context.unattended or context.execution_kind in {"job", "project_steward", "agent_check"}
                  or getattr(current, "attempt_id", None)
                  or getattr(current, "strict_project_scope", False))
    if restricted and (context.authenticated or context.private or screenshot):
        raise PermissionError("unattended authentication and screenshots are prohibited")

async def revalidate_authority(context, authorize, *, config=None):
    """Recheck trusted execution identity, then the current outbound policy."""
    from src.services.turn_context import get_turn_context
    current = get_turn_context()
    turn = context.turn_context
    kind = context.execution_kind
    if kind not in {"interactive", "job", "project_steward", "agent_check", "aoidots"}:
        raise PermissionError("authority_revoked")
    # A Job identity comes from the server turn, never from the caller's
    # self-declared acquisition kind.  Do not permit a downgrade to bypass
    # unattended restrictions or the Job authority guard.
    if getattr(current, "attempt_id", None) and kind != "job":
        raise PermissionError("authority_revoked")
    # A strict project scope is server-issued.  Until its caller is wired to
    # identify the execution explicitly, fail closed rather than allowing a
    # request field to bypass current Project ownership checks.
    if (getattr(current, "strict_project_scope", False)
            and not getattr(current, "attempt_id", None)
            and kind != "project_steward"):
        raise PermissionError("authority_revoked")
    if kind == "agent_check":
        raise PermissionError("authority_revoked")
    if kind != "interactive":
        user_id = str(getattr(turn, "user_id", None) or "")
        if not user_id or user_id != str(getattr(current, "user_id", None) or ""):
            raise PermissionError("authority_revoked")
    if kind == "job" or getattr(current, "agent_execution_binding", None) is not None:
        if (turn is None or getattr(current, "agent_execution_binding", None) is None
                or getattr(turn, "agent_execution_binding", None) != current.agent_execution_binding):
            raise PermissionError("authority_revoked")
        if any(getattr(turn, key, None) != getattr(current, key, None)
               for key in ("user_id", "project_id", "session_id", "attempt_id")):
            raise PermissionError("authority_revoked")
        from src.services.agent_authority_guard import guard_agent_tool_call_async
        decision = await guard_agent_tool_call_async(context.tool_name, config=config)
        if not decision.allowed:
            raise PermissionError("authority_revoked")
    if kind == "project_steward":
        import uuid
        from src.memory.database import get_database_manager
        from src.memory.models import Project
        project_id = getattr(turn, "project_id", None)
        if not project_id or str(project_id) != str(getattr(current, "project_id", None) or ""):
            raise PermissionError("authority_revoked")
        try:
            project_id = uuid.UUID(str(project_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PermissionError("authority_revoked") from exc
        session = await get_database_manager().get_session()
        try:
            project = await session.get(Project, project_id)
            if (project is None or project.deleted_at is not None or project.is_completed
                    or not project.owner_id or str(project.owner_id) != user_id):
                raise PermissionError("authority_revoked")
        finally:
            await session.close()
    if authorize is None:
        raise PermissionError("authority evaluator is required")
    await authorize(context)
    from src.services.search_egress_policy import approved_public_egress, is_enterprise_profile
    if is_enterprise_profile() and not approved_public_egress(config):
        raise AcquisitionError(FailureReason.POLICY_DENIED, "Enterprise public HTTP egress is not approved")
