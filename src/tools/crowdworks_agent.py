"""Chat の依頼から CrowdWorks の一覧・詳細と応募案を扱う道具。"""

from __future__ import annotations

from collections import OrderedDict
import math
import re
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from ..services.marketplace.crowdworks_scan_records import scan_run_condition
from sqlalchemy import select

from ..memory.database import get_database_manager
from ..memory.models.operations import (
    ApplicationDraft,
    EngagementOpportunity,
    ExternalAction,
    ExternalConnection,
    OpportunityEvaluation,
)
from ..services.marketplace.crowdworks_action import CURRENCY, CrowdWorksPolicy
from ..services.marketplace.crowdworks_application_qa import (
    application_copy_qa,
)
from ..services.user_settings_service import get_crowdworks_applicant_profile
from ..services.marketplace.crowdworks_brief import (
    DETAIL_UNAVAILABLE_ERROR_CODES,
    DETAIL_UNAVAILABLE_MESSAGES,
    DETAIL_UNAVAILABLE_REASON_BY_ERROR_CODE,
    DETAIL_UNAVAILABLE_SCAN_REASON_CODES,
    crowdworks_brief_status,
    crowdworks_unavailable_reason,
)
from ..services.marketplace.crowdworks_deadline import _deadline_state, crowdworks_deadline
from ..services.marketplace.crowdworks_requirements import (
    classify_missing_requirements,
    normalize_evaluation_requirement_findings,
)
from ..services.marketplace.crowdworks_source import (
    CrowdWorksListingUnavailable,
    CrowdWorksSource,
    _DETAIL_FRESH_WINDOW,
)
from ..services.marketplace.crowdworks_execution import CrowdWorksExecutionService
from ..services.operations_service import (
    OperationsConflictError,
    create_operations_service,
    sha256_json,
)
from ..services.project_context import get_runtime_project_context
from ..services.turn_context import get_turn_context
from .core import tool
from .operations_direct import _effective_project_id, _turn_actor


_CROWDWORKS_ACTION_TYPE = "engagement.submit_application"
_CROWDWORKS_LIST_LIMIT = 100
_CROWDWORKS_CANDIDATE_WINDOW = _DETAIL_FRESH_WINDOW
_CROWDWORKS_CANDIDATE_PAGE = 500
_CROWDWORKS_CANDIDATE_MAX_PAGES = 4
_QUESTION_NUMBER_PREFIX = re.compile(
    r"(?m)^\s*(?:\d+\s*[.)、:：]\s*|[・●•◦▪‣\-*]+\s*)"
)
_QUESTION_BOILERPLATE = (
    "教えていただけると助かります",
    "教えていただけますでしょうか",
    "教えていただけますか",
    "教えて頂けますか",
    "ご教示いただけますでしょうか",
    "ご教示いただけますか",
    "ご教示ください",
    "お知らせいただけますか",
    "お知らせください",
    "ご確認いただけますか",
    "ご確認ください",
    "確認していただけますか",
    "確認できますか",
    "教えてください",
    "教えて下さい",
    "について",
    "お願いいたします",
    "お願いします",
    "でしょうか",
    "ですか",
    "ますか",
)
_BROWSER_FIXED_CODES = frozenset({
    "browser_backend_unavailable",
    "browser_login_required",
    "browser_unavailable",
    "browser_restart_limit",
    "bridge_browser_command_unavailable",
    "bridge_device_not_found",
    "bridge_device_offline",
    "bridge_disconnected",
    "crowdworks_browser_session_unavailable",
    "crowdworks_browser_busy",
    "crowdworks_operation_lock_required",
    "agent_browser_session_faulted",
})


@dataclass(frozen=True)
class _CrowdWorksScope:
    operations: Any
    connection: Any | None
    policy_service: Any
    policy_revision: Any | None
    policy: CrowdWorksPolicy | None
    in_scan: bool = False


@asynccontextmanager
async def _session_scope():
    session = await get_database_manager().get_session()
    try:
        yield session
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            result = close()
            if hasattr(result, "__await__"):
                await result


def _turn_config() -> Any:
    turn = get_turn_context()
    config = getattr(turn, "agent_execution_config", None)
    if config is not None:
        return getattr(config, "config", config)
    runtime_context = get_runtime_project_context()
    if isinstance(runtime_context, dict):
        return runtime_context.get("agent_execution_config", runtime_context.get("config"))
    return None


def _bounded_limit(value: Any, *, default: int, maximum: int) -> int:
    if type(value) is not int:
        return default
    return max(1, min(maximum, value))


# runtime.agent_run_max_total_tokens is global, so one run must stay small.
_READ_JOB_BRIEF_CHARS = 6_000
_RUN_MAX_JOB_READS = 6
_RUN_USAGE_MAX_ENTRIES = 256
_run_usage: "OrderedDict[tuple[str | None, str | None], dict[str, Any]]" = OrderedDict()


async def _resolve_scope(
    session: Any,
    actor: dict[str, Any],
    project_id: str | None,
    config: Any,
) -> _CrowdWorksScope:
    """Resolve only a CrowdWorks connection visible to this authenticated turn."""

    from ..memory.models.agent_automation import AgentActionPolicy
    from ..services.agent_action_policy_service import AgentActionPolicyService

    operations = create_operations_service()
    policy_service = AgentActionPolicyService(
        db_manager=get_database_manager(),
        config=config,
    )
    try:
        visible_connections = await operations.list_connections(
            session,
            actor,
            project_id=project_id,
            limit=100,
        )
    except Exception:
        return _CrowdWorksScope(operations, None, policy_service, None, None)

    owner_id = UUID(str(actor["id"]))
    project_value = UUID(str(project_id)) if project_id else None
    visible_ids = {
        str(row.get("id"))
        for row in visible_connections
        if isinstance(row, dict)
        and row.get("provider_key") == "crowdworks"
        and (
            str(row.get("project_id")) if row.get("project_id") else None
        ) == (str(project_value) if project_value else None)
    }
    if not visible_ids:
        return _CrowdWorksScope(operations, None, policy_service, None, None)

    connection_rows: dict[str, Any] = {}
    for connection_id in visible_ids:
        try:
            connection = await session.get(ExternalConnection, UUID(connection_id))
        except (TypeError, ValueError):
            continue
        if (
            connection is not None
            and connection.owner_user_id == owner_id
            and connection.provider_key == "crowdworks"
            and connection.project_id == project_value
        ):
            connection_rows[str(connection.id)] = connection

    scan_binding: tuple[str, str, str, str] | None = None
    scan_agent_id: UUID | None = None
    from ..services.marketplace.crowdworks_automation import current_scan
    direct = current_scan()
    if direct is not None:
        if not await direct.valid(session, str(owner_id), project_id):
            return _CrowdWorksScope(operations, None, policy_service, None, None)
        scan_binding = (direct.connection_id, direct.policy_id, direct.policy_revision_id, direct.policy_hash)
        scan_agent_id = UUID(direct.agent_id)
    policies = (await session.scalars(
        select(AgentActionPolicy).where(AgentActionPolicy.state == "active")
        .order_by(AgentActionPolicy.created_at.desc()).limit(50)
    )).all()
    for policy_row in policies:
        if scan_binding is not None and (
                str(policy_row.id) != scan_binding[1] or policy_row.agent_id != scan_agent_id):
            continue
        revision = await policy_service.current(session, policy_row.id)
        if (
            revision is None
            or revision.action_type != _CROWDWORKS_ACTION_TYPE
            or str(revision.connection_id or "") not in connection_rows
            or (scan_binding is not None and (str(revision.connection_id or "") != scan_binding[0]
                                               or str(revision.id) != scan_binding[2]
                                               or str(revision.content_hash or "").lower() != scan_binding[3]))
        ):
            continue
        try:
            policy = CrowdWorksPolicy.model_validate(revision.constraints_json)
        except Exception:
            policy = None
        return _CrowdWorksScope(
            operations,
            connection_rows[str(revision.connection_id)],
            policy_service,
            revision,
            policy,
            in_scan=scan_binding is not None,
        )

    if scan_binding is not None:
        return _CrowdWorksScope(operations, None, policy_service, None, None)

    if len(connection_rows) == 1:
        connection = next(iter(connection_rows.values()))
        return _CrowdWorksScope(operations, connection, policy_service, None, None)
    return _CrowdWorksScope(operations, None, policy_service, None, None)


def _reward_terms(row: Any) -> tuple[float | None, str | None, str | None]:
    """``(金額, 種別, 単位)``。詳細本文に単価・時給・月額があれば一覧の予算帯より優先する。"""

    from ..services.marketplace.crowdworks_scan_records import opportunity_reward_terms

    return opportunity_reward_terms(row)


def _run_usage_entry() -> dict[str, Any] | None:
    """Per-turn usage; None outside a turn (nothing to bound)."""

    turn = get_turn_context()
    key = (getattr(turn, "session_id", None), getattr(turn, "message_id", None))
    if turn is None or key == (None, None):
        return None
    entry = _run_usage.setdefault(key, {"candidates": None, "job_reads": set()})
    _run_usage.move_to_end(key)
    while len(_run_usage) > _RUN_USAGE_MAX_ENTRIES:
        _run_usage.popitem(last=False)
    return entry


async def _scan_run(session: Any, actor: dict[str, Any]) -> tuple[UUID, UUID] | None:
    """Return (scan run, connection) when this turn runs inside a CrowdWorks scan."""

    from ..services.marketplace.crowdworks_automation import current_scan
    direct = current_scan()
    if direct is None or not await direct.valid(session, str(actor["id"]), _effective_project_id(None)):
        return None
    return UUID(direct.run_id), UUID(direct.connection_id)


async def _record_scan_stage(session: Any, actor: dict[str, Any], opportunity_ids: list[Any], stage: str) -> int | None:
    """Best-effort record of what this scan run saw; returns the recorded count inside a scan run."""

    from ..services.marketplace.crowdworks_scan_records import record_scan_items

    try:
        binding = await _scan_run(session, actor)
        if binding is None or not opportunity_ids:
            return None
        count = await record_scan_items(session, run_id=binding[0], owner_user_id=actor["id"],
                                        connection_id=binding[1], opportunity_ids=opportunity_ids, stage=stage)
        await session.commit()
        return count
    except Exception:
        rollback = getattr(session, "rollback", None)
        if callable(rollback):
            result = rollback()
            if hasattr(result, "__await__"):
                await result
        return None


def _clearly_unsuitable_candidate(row: Any, policy: CrowdWorksPolicy | None) -> bool:
    """Drop rows no applicant-side AI work can profit from, to keep runs small.

    題名・一覧の概要の言葉は ``crowdworks_listing_fit`` の定数が正本。詳細を読む前に除外して、
    1 回の検索で数件しか無い詳しく読む枠を、肉声の収録や対面の案件に使わない。
    """

    from ..services.marketplace.crowdworks_listing_fit import listing_summary, unsuitable_listing_word

    title = str(getattr(row, "title", "") or "")
    if unsuitable_listing_word(title, listing_summary(row)) is not None:
        return True
    reward, reward_type, _unit = _reward_terms(row)
    if policy is None or reward is None or reward_type == "per_unit":
        # 単価型は件数で総額が決まるため、単価だけで最低報酬未満とはしない。
        return False
    if reward_type == "hourly":
        return reward < policy.min_profit_per_hour
    # 報酬の全額が利益でも最低利益に届かない案件だけを外す。
    return reward < policy.min_expected_profit


def _job_summary(row: Any, *, detail_captured: bool | None = None, deadline_at: str | None = None) -> dict[str, Any]:
    reward_yen, reward_type, reward_unit = _reward_terms(row)
    result: dict[str, Any] = {
        "opportunity_id": str(row.id),
        "title": str(getattr(row, "title", "") or "")[:60],
        "reward_yen": reward_yen,
        "reward_type": reward_type,
    }
    if reward_unit:
        result["reward_unit"] = reward_unit
    if detail_captured is not None:
        result["detail_captured"] = bool(detail_captured)
        result["deadline_at"] = deadline_at
    return result


def _browser_skip_code(resolution: Any = None, error: BaseException | None = None) -> str | None:
    code = (
        getattr(resolution, "skip_code", None)
        or getattr(resolution, "reason_code", None)
        if resolution is not None
        else None
    )
    if code in {"skipped_browser_login_required", "skipped_browser_unavailable"}:
        return code
    raw = (
        getattr(error, "crowdworks_error_code", None)
        or getattr(error, "code", None)
        or (str(error) if error is not None else None)
    )
    if raw in {"browser_login_required", "skipped_browser_login_required"}:
        return "skipped_browser_login_required"
    if raw in _BROWSER_FIXED_CODES or raw == "skipped_browser_unavailable":
        return "skipped_browser_unavailable"
    return None


async def _load_opportunity(
    session: Any,
    actor: dict[str, Any],
    scope: _CrowdWorksScope,
    opportunity_id: UUID,
) -> Any | None:
    if scope.connection is None:
        return None
    return await session.scalar(
        select(EngagementOpportunity).where(
            EngagementOpportunity.id == opportunity_id,
            EngagementOpportunity.owner_user_id == UUID(str(actor["id"])),
            EngagementOpportunity.connection_id == scope.connection.id,
            EngagementOpportunity.project_id == scope.connection.project_id,
        )
    )


async def _has_draft_or_action(session: Any, opportunity_id: UUID) -> bool:
    draft_id = await session.scalar(
        select(ApplicationDraft.id)
        .where(ApplicationDraft.opportunity_id == opportunity_id)
        .limit(1)
    )
    action_id = await session.scalar(
        select(ExternalAction.id)
        .where(ExternalAction.opportunity_id == opportunity_id)
        .limit(1)
    )
    return draft_id is not None or action_id is not None


def _normalize_question_line(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = _QUESTION_NUMBER_PREFIX.sub("", normalized)
    for phrase in _QUESTION_BOILERPLATE:
        normalized = normalized.replace(unicodedata.normalize("NFKC", phrase).casefold(), "")
    return "".join(
        character
        for character in normalized
        if not character.isspace()
        and unicodedata.category(character)[0] not in {"P", "S", "Z"}
    )


def _question_reason(message: str, questions: list[str]) -> str | None:
    if not questions:
        return None
    normalized_questions = [_normalize_question_line(question) for question in questions]
    if any(not question for question in normalized_questions):
        return "question_missing"
    if len(set(normalized_questions)) != len(normalized_questions):
        return "duplicate_question"
    normalized_message = _normalize_question_line(message)
    if any(normalized_message.count(question) >= 2 for question in normalized_questions):
        return "duplicate_question"
    # The persisted Action gate checks each clarification string verbatim.
    # Reject before creating an Evaluation/Draft when that exact binding would fail.
    if any(
        question not in normalized_message or original not in message
        for question, original in zip(normalized_questions, questions, strict=True)
    ):
        return "question_missing"
    return None


async def _find_existing_action(
    session: Any,
    *,
    actor: dict[str, Any],
    project_id: str | None,
    idempotency_key: str,
) -> Any | None:
    query = select(ExternalAction).where(
        ExternalAction.owner_user_id == UUID(str(actor["id"])),
        ExternalAction.idempotency_key == idempotency_key,
    )
    if project_id is None:
        query = query.where(ExternalAction.project_id.is_(None))
    else:
        query = query.where(ExternalAction.project_id == UUID(str(project_id)))
    return await session.scalar(query.order_by(ExternalAction.created_at.desc()).limit(1))


async def _idempotent_action_result(
    session: Any,
    action: Any,
    *,
    scope: _CrowdWorksScope,
    opportunity_id: UUID,
    message: str,
    effort: float,
    revenue: float,
    cost: float,
    fit: str,
    offered_price: float,
    delivery_estimate: str,
    findings: list[Any],
) -> dict[str, Any]:
    if (
        scope.connection is None
        or action.action_type != _CROWDWORKS_ACTION_TYPE
        or action.connection_id != scope.connection.id
        or action.opportunity_id != opportunity_id
        or action.status != "proposed"
    ):
        return {"accepted": False, "reason_code": "idempotency_key_conflict"}
    draft = await session.get(ApplicationDraft, action.application_draft_id)
    evaluation = await session.scalar(
        select(OpportunityEvaluation)
        .where(OpportunityEvaluation.opportunity_id == opportunity_id)
        .order_by(OpportunityEvaluation.version.desc(), OpportunityEvaluation.id.desc())
        .limit(1)
    )
    if (
        draft is None
        or evaluation is None
        or draft.message != message
        or float(draft.offered_price or 0) != offered_price
        or (draft.delivery_estimate or "") != delivery_estimate
        or float(evaluation.estimated_effort_hours or 0) != effort
        or float(evaluation.estimated_revenue or 0) != revenue
        or float(evaluation.estimated_cost or 0) != cost
        or (evaluation.summary or "") != fit
        or list(evaluation.missing_requirements or []) != findings
    ):
        return {"accepted": False, "reason_code": "idempotency_key_conflict"}
    return {
        "accepted": True,
        "evaluation_id": str(evaluation.id),
        "draft_id": str(draft.id),
        "action_id": str(action.id),
        "status": "proposed",
        "summary": "利用者の承認を待ちます。応募は承認のあと、利用者が CrowdWorks で行います。",
    }


async def _proposal_origin(session: Any, actor: dict[str, Any], project_id: str | None) -> tuple[Any | None, dict[str, Any]]:
    """応募案を作った担当の記録。受注後の作業は、この担当に割り当てる。

    自動化の巡回は Job を持たないので、応募案ごとに担当の実行記録を1件残す。
    """
    from ..services.marketplace.crowdworks_automation import current_scan

    direct = current_scan()
    if direct is not None:
        from ..memory.models import AgentRun

        now = datetime.utcnow()
        run = AgentRun(
            id=uuid4(), user_id=str(actor["id"]), project_id=UUID(str(project_id)) if project_id else None,
            agent_id=UUID(direct.agent_id), agent_revision_id=UUID(direct.agent_revision_id),
            run_type="automation", status="running", title="CrowdWorks 案件巡回",
            run_metadata={"automation_run_id": str(direct.run_id)}, started_at=now,
        )
        session.add(run)
        await session.flush()
        return run, {"origin_agent_id": run.agent_id, "origin_agent_run_id": run.id}
    turn = get_turn_context()
    if turn is None or not getattr(turn, "job_id", None):
        return None, {}
    return None, {"origin_agent_id": getattr(turn, "agent_id", None),
                  "origin_agent_run_id": getattr(turn, "attempt_id", None),
                  "origin_work_item_id": getattr(turn, "step_id", None)}


async def _check_proposal_capacity(
    session: Any,
    scope: _CrowdWorksScope,
) -> bool:
    if scope.policy_revision is None or scope.policy_service is None:
        return False
    try:
        capacity = await scope.policy_service.proposal_capacity(
            session,
            policy_revision_id=scope.policy_revision.id,
        )
    except Exception:
        return False
    return type(capacity) is int and capacity > 0


async def _load_turn_pins(session: Any) -> Any | None:
    turn = get_turn_context()
    agent_id = getattr(turn, "agent_id", None)
    revision_id = getattr(turn, "agent_revision_id", None)
    if not agent_id or not revision_id:
        return None
    try:
        from ..services.agent_model_routing import load_pinned_agent_pins

        return await load_pinned_agent_pins(
            session,
            agent_revision_id=revision_id,
            agent_id=agent_id,
        )
    except Exception:
        return None


async def _notify_scan_precondition(session: Any, scope: _CrowdWorksScope, code: str) -> None:
    """既存の通知台帳で定期検索のブラウザ前提不足を利用者に伝える。"""
    if not scope.in_scan or code not in {"skipped_browser_unavailable", "skipped_browser_login_required"}:
        return
    from ..services.marketplace.crowdworks_scan_notifications import CrowdWorksScanNotifications, ScanNotificationResult

    service = CrowdWorksScanNotifications()
    connection_id = scope.connection.id

    async def lock_connection():
        with session.no_autoflush:
            result = await session.execute(
                select(ExternalConnection).where(ExternalConnection.id == connection_id)
                .with_for_update().execution_options(populate_existing=True)
            )
        return result.scalar_one_or_none()

    try:
        connection = await lock_connection()
        if connection is None:
            await session.rollback()
            return
        if not await service._begin_scan_notification_attempt(session, connection=connection, reason_code=code):
            await session.commit()
            return
        sent = await service._persist_scan_notification(
            session, connection=connection, reason_code=code, count=0, unit_kind="listing",
        )
        connection = await lock_connection()
        if connection is None:
            return
        await service._record_scan_notification_outcome(
            session, connection=connection, result=ScanNotificationResult(),
            reason_code=code, sent=sent, update_last_scan=False,
        )
    except Exception:
        await session.rollback()


_LISTING_FAILURE_MESSAGES = {
    "crowdworks_listing_unavailable": (
        "CrowdWorksの案件一覧を取得できませんでした。一覧ページが表示されず、案件カードを読み取れていません。"
    ),
    "crowdworks_listing_blocked": (
        "CrowdWorksの案件一覧を取得できませんでした。アクセス制限・ボット対策・障害ページなどが表示されています。"
    ),
    "crowdworks_listing_markup_changed": (
        "CrowdWorksの案件一覧を取得できませんでした。件数の表示はあるのに案件リンクを認識できません"
        "（CrowdWorksの画面構造が変わった可能性があります）。"
    ),
    "skipped_browser_login_required": (
        "CrowdWorksの案件一覧を取得できませんでした。巡回用ブラウザがCrowdWorksにログインしていません。"
    ),
}
_LISTING_FAILURE_NOTE = (
    "案件が0件だったのではなく、一覧を取得できていません。『一覧取得0件・案件なし』とは書かず、"
    "『一覧の取得に失敗した』と理由コードを最終結果に記載してください。"
    "保存済みの候補の確認は続けて構いません。"
)


async def _listing_failure_result(
    session: Any, scope: _CrowdWorksScope, failure: CrowdWorksListingUnavailable,
) -> dict[str, Any]:
    """一覧を取得できなかったことを、成功の 0 件と区別できる結果にして返す。

    検索 run には、この結果が理由コード付きのツール失敗として残る。ログインが切れて
    いるときだけは既存のログイン要求通知に乗せる。
    """
    skip_code = _browser_skip_code(error=failure)
    if skip_code:
        await _notify_scan_precondition(session, scope, skip_code)
    code = skip_code or failure.crowdworks_error_code
    return {
        "error_code": code,
        "listing_state": "unavailable",
        "message": _LISTING_FAILURE_MESSAGES.get(code, "CrowdWorksの案件一覧を取得できませんでした。"),
        "note": _LISTING_FAILURE_NOTE,
    }


@tool
async def crowdworks_list_jobs(limit: int = 30) -> dict[str, Any]:
    """CrowdWorksの一覧を1回取得して保存し、件数を返します。fetchedは一覧で見た全件、createdはそのうち新規保存した件数です。案件はcrowdworks_candidatesで確認します。一覧を取得できなかったときは0件ではなくerror_code（crowdworks_listing_unavailable / crowdworks_listing_blocked / crowdworks_listing_markup_changed / skipped_browser_login_required など）を返すので、案件なしとは区別して報告してください。"""

    actor = _turn_actor()
    project_id = _effective_project_id(None)
    config = _turn_config()
    bounded_limit = _bounded_limit(limit, default=30, maximum=_CROWDWORKS_LIST_LIMIT)
    async with _session_scope() as session:
        scope = await _resolve_scope(session, actor, project_id, config)
        if scope.connection is None:
            return {"error_code": "crowdworks_connection_unavailable"}
        if scope.policy is None:
            return {"error_code": "crowdworks_policy_unavailable"}
        source = CrowdWorksSource(operations=scope.operations, config=config)
        try:
            resolution = await source._bridge(str(actor["id"]))
        except Exception as exc:
            code = _browser_skip_code(error=exc)
            if code:
                await _notify_scan_precondition(session, scope, code)
                return {"error_code": code}
            raise
        if not resolution.ready or resolution.bridge is None:
            code = _browser_skip_code(resolution=resolution) or "skipped_browser_unavailable"
            await _notify_scan_precondition(session, scope, code)
            return {"error_code": code}
        try:
            listing = await source.ingest_listings(
                session,
                owner_user_id=str(actor["id"]),
                connection_id=scope.connection.id,
                project_id=scope.connection.project_id,
                search_urls=list(scope.policy.search_urls),
                max_pages=scope.policy.max_pages_per_scan,
                max_items=bounded_limit,
                device_id=resolution.device_id,
            )
        except CrowdWorksListingUnavailable as exc:
            return await _listing_failure_result(session, scope, exc)
        except Exception as exc:
            code = _browser_skip_code(error=exc)
            if code:
                await _notify_scan_precondition(session, scope, code)
                return {"error_code": code}
            raise
        if listing.get("error_code"):
            code = _browser_skip_code(
                error=RuntimeError(str(listing.get("error_code") or ""))
            )
            if code:
                await _notify_scan_precondition(session, scope, code)
            return {"error_code": code or "crowdworks_listing_failed"}
        listed_in_run = await _record_scan_stage(
            session, actor, list(listing.get("seen_opportunity_ids") or []), "listed")
        result = {
            # 一覧ページで見た全件（既知の案件を含む）。検索 run の listed 件数と同じ数え方。
            "fetched": listing.get("listing_count"),
            "created": listing.get("created_count"),
            "next_step": "crowdworks_candidates で候補を確認してください",
        }
        if listed_in_run is not None:
            result["listed_in_run"] = listed_in_run
        if listing.get("listing_incomplete_code"):
            # 読めた分は保存したが、取得できなかったページ / 検索 URL があった。
            result["listing_incomplete_code"] = listing["listing_incomplete_code"]
            result["note"] = (
                "一覧の一部を取得できませんでした。件数は取得できた範囲です。"
                "最終結果に、一覧が不完全だったことと理由コードを記載してください。"
            )
        return result


async def _record_filtered_candidates(session: Any, actor: dict[str, Any], filtered: list[tuple[Any, str, str]]) -> None:
    """Rows this run listed but the candidate filter dropped are stored as rejected."""

    from ..services.marketplace.crowdworks_scan_records import record_scan_assessment
    from ..memory.models.operations import CrowdWorksScanItem

    if not filtered:
        return
    try:
        binding = await _scan_run(session, actor)
        if binding is None:
            return
        listed = set((await session.scalars(select(CrowdWorksScanItem.opportunity_id).where(
            scan_run_condition(binding[0]),
            CrowdWorksScanItem.decision.is_(None),
            CrowdWorksScanItem.opportunity_id.in_([row.id for row, _, _ in filtered]),
        ))).all())
        for row, code, reason in filtered:
            if row.id in listed:
                await record_scan_assessment(
                    session, run_id=binding[0], owner_user_id=actor["id"], connection_id=binding[1],
                    opportunity=row, decision="rejected", reason=reason, reason_code=code,
                    assessed_by="filter", create_evaluation=False,
                )
        await session.commit()
    except Exception:
        await session.rollback()


@tool
async def crowdworks_candidates(limit: int = 20) -> dict[str, Any]:
    """直近14日以内の詳細読取候補を本文なしで返します。評価済みで内容もプロフィールも変わっていない案件は含めず、未評価の案件を優先します。保留の理由が解消した案件・内容が変わった案件・プロフィールが更新された案件は evaluation 付きで再評価の対象に戻ります。"""

    actor = _turn_actor()
    project_id = _effective_project_id(None)
    config = _turn_config()
    bounded_limit = _bounded_limit(limit, default=10, maximum=30)
    from ..services.marketplace.crowdworks_automation import current_scan
    direct_scan = current_scan() is not None
    usage = _run_usage_entry()
    if usage is not None:
        # A model may lose the earlier result; repeat it instead of refusing,
        # so the run stays bounded without a dead end.
        if usage.get("candidates") is not None:
            return usage["candidates"]
    async with _session_scope() as session:
        scope = await _resolve_scope(session, actor, project_id, config)
        if scope.connection is None:
            return {"error_code": "crowdworks_connection_unavailable"}
        has_draft = select(ApplicationDraft.id).where(
            ApplicationDraft.opportunity_id == EngagementOpportunity.id
        ).exists()
        has_action = select(ExternalAction.id).where(
            ExternalAction.opportunity_id == EngagementOpportunity.id
        ).exists()
        cutoff = (datetime.now(timezone.utc) - _CROWDWORKS_CANDIDATE_WINDOW).replace(tzinfo=None)
        from ..memory.models.operations import CrowdWorksScanItem
        from ..services.marketplace.crowdworks_listing_fit import listing_fit_rank, listing_summary
        from ..services.marketplace.crowdworks_scan_records import candidate_sort_key, candidate_states

        base_query = (
            select(EngagementOpportunity)
            .where(
                EngagementOpportunity.owner_user_id == UUID(str(actor["id"])),
                EngagementOpportunity.connection_id == scope.connection.id,
                EngagementOpportunity.project_id == scope.connection.project_id,
                EngagementOpportunity.status == "open",
                EngagementOpportunity.created_at >= cutoff,
                EngagementOpportunity.source_url.like("https://crowdworks.jp/public/jobs/%"),
                ~has_draft,
                ~has_action,
            )
            .order_by(
                EngagementOpportunity.created_at.asc() if direct_scan else EngagementOpportunity.created_at.desc(),
                EngagementOpportunity.id.asc() if direct_scan else EngagementOpportunity.id.desc(),
            )
        )
        filtered: list[tuple[Any, str, str]] = []
        ranked: list[tuple[tuple[int, int, int, float], dict[str, Any]]] = []
        skipped = {"evaluated": 0, "on_hold": 0}
        considered: set[Any] = set()

        async def consider(rows: list[Any]) -> None:
            kept: list[tuple[Any, str | None]] = []
            for row in rows:
                if row.id in considered:
                    continue
                considered.add(row.id)
                deadline_at, deadline_status = _deadline_state(row)
                if deadline_status == "expired":
                    filtered.append((row, "deadline_expired", "応募期限を過ぎているため非採用。"))
                    continue
                if _clearly_unsuitable_candidate(row, scope.policy):
                    filtered.append((row, "clearly_unsuitable", "一覧の題名・概要から AI で仕上げられない作業か、最低報酬未満のため非採用。"))
                    continue
                kept.append((row, deadline_at))
            # 評価済みで、評価後に案件内容も応募者プロフィールも変わっていない案件は外す。毎時の検索が
            # 報酬の高い同じ数件を読み直し、ほかの案件を一度も読まない状態にしない。
            states, page_skipped = await candidate_states(session, [row for row, _ in kept], owner_user_id=actor["id"])
            skipped["evaluated"] += page_skipped["evaluated"]
            skipped["on_hold"] += page_skipped["on_hold"]
            for row, deadline_at in kept:
                state = states.get(row.id)
                if state is None:
                    continue
                snapshot = row.source_snapshot_json if isinstance(row.source_snapshot_json, dict) else {}
                summary = _job_summary(
                    row,
                    detail_captured=(
                        snapshot.get("detail_capture_status") == "complete"
                        and crowdworks_brief_status(snapshot, row.source_text) == "complete"
                    ),
                    deadline_at=deadline_at,
                )
                summary["evaluation"] = state.kind
                if state.previous_decision:
                    summary["previous_decision"] = state.previous_decision
                fit = listing_fit_rank(getattr(row, "title", ""), listing_summary(row))
                key = candidate_sort_key(state, summary.get("reward_yen"), fit)
                if direct_scan:
                    # Retry candidates rotate behind unattempted ones, regardless of
                    # whether a prior run read the body or failed before saving.
                    key = (state.offers, key[0], key[2], key[3])
                ranked.append((key, summary))

        # 保留（pending）の案件は、新しい順のページの奥に沈んでいても先に確かめる。新着の未評価の案件で
        # 候補が埋まると下のページ送りが途中で止まり、プロフィールの入力で理由が解消した保留の案件が
        # 再評価されないままになるため。
        held_ids = select(CrowdWorksScanItem.opportunity_id).where(
            CrowdWorksScanItem.decision == "pending",
            CrowdWorksScanItem.assessed_by == "agent",
        )
        await consider((await session.scalars(
            base_query.where(EngagementOpportunity.id.in_(held_ids)).limit(_CROWDWORKS_CANDIDATE_PAGE)
        )).all())
        # 新しい順に 500 件ずつ読む。評価済み・除外条件の案件が先頭に溜まっても、その後ろの未評価の案件へ
        # 届くよう、候補が十分（要求数の 3 倍）集まるか、期間内の案件を読み切るまで次のページへ進む。
        window_complete = False
        # The direct scan has a finite 14-day window. Walk it fully so an
        # arbitrary first-2000 cutoff cannot hide eligible newer/older rows.
        page = 0
        while direct_scan or page < _CROWDWORKS_CANDIDATE_MAX_PAGES:
            rows = (await session.scalars(
                base_query.limit(_CROWDWORKS_CANDIDATE_PAGE).offset(page * _CROWDWORKS_CANDIDATE_PAGE)
            )).all()
            await consider(rows)
            if len(rows) < _CROWDWORKS_CANDIDATE_PAGE:
                window_complete = True
                break
            if not direct_scan and len(ranked) >= bounded_limit * 3:
                break
            page += 1
        # 保留が解消した案件 → 未評価（同じ案件を何度も候補に出した run が多いほど後ろ。同じ段では
        # AI で仕上げやすい作業を先に、その中は報酬の高い順）→ プロフィール更新で再評価する案件。
        ranked.sort(key=lambda entry: entry[0])
        jobs = [summary for _, summary in ranked]
        result = {"jobs": jobs[:bounded_limit], "skipped_evaluated": skipped["evaluated"], "on_hold": skipped["on_hold"]}
        if direct_scan:
            result.update(eligible_in_window=len(jobs), window_complete=window_complete)
        await _record_filtered_candidates(session, actor, filtered)
        await _record_scan_stage(session, actor, [job["opportunity_id"] for job in result["jobs"]], "candidate")
        if usage is not None:
            usage["candidates"] = result
        return result


async def _detail_unavailable_result(session: Any, actor: dict[str, Any], row: Any, reason: str) -> dict[str, Any]:
    """本文を取得できない案件を、detail_read にせず理由付きで検索 run に残して返す。"""

    from ..services.marketplace.crowdworks_scan_records import record_scan_assessment

    message = DETAIL_UNAVAILABLE_MESSAGES[reason]
    scan_code = DETAIL_UNAVAILABLE_SCAN_REASON_CODES[reason]
    assessment_recorded = False
    try:
        binding = await _scan_run(session, actor)
        if binding is not None and row.connection_id == binding[1]:
            await record_scan_assessment(
                session, run_id=binding[0], owner_user_id=actor["id"], connection_id=binding[1],
                opportunity=row, decision="rejected", reason=message, reason_code=scan_code,
                assessed_by="system", create_evaluation=False,
            )
            await session.commit()
            assessment_recorded = True
    except Exception:
        rollback = getattr(session, "rollback", None)
        if callable(rollback):
            result = rollback()
            if hasattr(result, "__await__"):
                await result
    return {
        "opportunity_id": str(row.id),
        "error_code": DETAIL_UNAVAILABLE_ERROR_CODES[reason],
        "detail_unavailable_reason": reason,
        "assessment_recorded": assessment_recorded,
        "detail_body_captured": False,
        "message": message,
        "next_step": "依頼本文が無いため、この案件は応募対象にせず、条件を推測せずに見送ってください",
    }


@tool
async def crowdworks_read_job(opportunity_id: str) -> dict[str, Any]:
    """CrowdWorks案件の内部IDまたは公開案件番号から詳細を取得します。"""

    reference = str(opportunity_id).strip()
    try:
        identifier = UUID(reference)
    except (TypeError, ValueError):
        if not re.fullmatch(r"[0-9]{1,20}", reference):
            return {"error_code": "opportunity_id_invalid"}
        identifier = None
    from ..services.marketplace.crowdworks_automation import SCAN_DETAIL_LIMIT, current_scan
    read_limit = SCAN_DETAIL_LIMIT if current_scan() is not None else _RUN_MAX_JOB_READS
    usage = _run_usage_entry()
    if identifier is not None and usage is not None:
        reads = usage["job_reads"]
        if str(identifier) not in reads and len(reads) >= read_limit:
            return {
                "error_code": "job_read_limit_reached",
                "next_step": "これ以上読まず、読んだ案件から提案するか、条件に合う案件が無いと理由を返して終えてください",
            }
    actor = _turn_actor()
    project_id = _effective_project_id(None)
    config = _turn_config()
    async with _session_scope() as session:
        scope = await _resolve_scope(session, actor, project_id, config)
        if scope.connection is None:
            return {"error_code": "crowdworks_connection_unavailable"}
        if identifier is None:
            matches = (await session.scalars(
                select(EngagementOpportunity).where(
                    EngagementOpportunity.source_url.in_((
                        f"https://crowdworks.jp/public/jobs/{reference}",
                        f"https://crowdworks.jp/public/jobs/{reference}/",
                    )),
                    EngagementOpportunity.owner_user_id == UUID(str(actor["id"])),
                    EngagementOpportunity.connection_id == scope.connection.id,
                    EngagementOpportunity.project_id == scope.connection.project_id,
                ).limit(2)
            )).all()
            if len(matches) != 1:
                return {"error_code": "opportunity_not_found" if not matches else "opportunity_id_ambiguous"}
            row = matches[0]
            identifier = row.id
        else:
            row = await _load_opportunity(session, actor, scope, identifier)
        if row is None:
            return {"error_code": "opportunity_not_found"}
        if usage is not None:
            reads = usage["job_reads"]
            if str(identifier) not in reads and len(reads) >= read_limit:
                return {
                    "error_code": "job_read_limit_reached",
                    "next_step": "これ以上読まず、読んだ案件から提案するか、条件に合う案件が無いと理由を返して終えてください",
                }
            reads.add(str(identifier))
        if await _has_draft_or_action(session, identifier):
            return {"error_code": "already_has_draft_or_action"}
        if not isinstance(row.source_url, str) or not row.source_url:
            return {"error_code": "detail_source_url_missing"}
        snapshot = row.source_snapshot_json if isinstance(row.source_snapshot_json, dict) else {}
        if (
            snapshot.get("detail_capture_status") != "complete"
            or crowdworks_brief_status(snapshot, row.source_text) != "complete"
        ):
            source = CrowdWorksSource(operations=scope.operations, config=config)
            try:
                result = await source.fetch_one_pending_detail(
                    session,
                    owner_user_id=str(actor["id"]),
                    connection_id=scope.connection.id,
                    opportunity_id=str(identifier),
                    min_expected_profit=(scope.policy.min_expected_profit if scope.policy else 5000.0),
                    min_profit_per_hour=(scope.policy.min_profit_per_hour if scope.policy else 2500.0),
                )
            except Exception as exc:
                code = _browser_skip_code(error=exc)
                if code:
                    return {"error_code": code}
                unavailable = DETAIL_UNAVAILABLE_REASON_BY_ERROR_CODE.get(
                    getattr(exc, "crowdworks_error_code", None)
                )
                if unavailable is not None:
                    return await _detail_unavailable_result(session, actor, row, unavailable)
                return {"error_code": "crowdworks_detail_capture_failed"}
            if result.get("completed") != 1:
                # 再取得の上限などで取得できないとき、保存済みの本文が閲覧不可ページなら、その事実を返す。
                stored_reason = crowdworks_unavailable_reason(row.source_text)
                if stored_reason is not None:
                    return await _detail_unavailable_result(session, actor, row, stored_reason)
                return {"error_code": result.get("error_code") or "crowdworks_detail_not_completed"}
            row = await session.get(EngagementOpportunity, identifier, populate_existing=True)
            if row is None:
                return {"error_code": "opportunity_not_found"}
            snapshot = row.source_snapshot_json if isinstance(row.source_snapshot_json, dict) else {}
        deadline_at, deadline_status = _deadline_state(row)
        reward_yen, reward_type, reward_unit = _reward_terms(row)
        from ..services.marketplace.crowdworks_scan_records import (
            detail_brief,
            detail_captured,
            opportunity_conditions,
        )
        captured = detail_captured(row)
        conditions = opportunity_conditions(row)
        read_id = row.id
        result = {
            "opportunity_id": str(row.id),
            # True のとき brief_text は CrowdWorks 詳細ページから取得した依頼本文（概要欄と詳細欄）。
            "detail_body_captured": captured,
            "ai_usage_detected": conditions["ai_usage"],
            "personal_info_detected": conditions["personal_info_items"],
            "materials_detected": conditions["required_materials"],
            "title": str(row.title or "")[:1000],
            "url": row.source_url,
            "reward_yen": reward_yen,
            "reward_type": reward_type,
            "deadline_at": deadline_at,
            "deadline_status": deadline_status,
            "brief_text": detail_brief(row.source_text, limit=_READ_JOB_BRIEF_CHARS),
        }
        if reward_unit:
            result["reward_unit"] = reward_unit
        if captured:
            await _record_scan_stage(session, actor, [read_id], "detail_read")
        return result


async def _record_proposal_assessment(session: Any, actor: dict[str, Any], row: Any, decision: str, reason: str, *,
                                      reason_code: str | None = None, evaluation_id: Any = None) -> None:
    from ..services.marketplace.crowdworks_scan_records import record_scan_assessment

    try:
        binding = await _scan_run(session, actor)
        if binding is None or row.connection_id != binding[1]:
            return
        await record_scan_assessment(
            session, run_id=binding[0], owner_user_id=actor["id"], connection_id=binding[1],
            opportunity=row, decision=decision, reason=reason, reason_code=reason_code,
            evaluation_id=evaluation_id, create_evaluation=evaluation_id is None,
        )
        await session.commit()
    except Exception:
        await session.rollback()


@tool
async def crowdworks_record_assessment(
    opportunity_id: str,
    decision: str,
    reason: str,
    ai_usage: str,
    personal_info_required: str,
    required_materials: list[str] | None = None,
    personal_info_items: list[str] | None = None,
    hold_reason_code: str | None = None,
) -> dict[str, Any]:
    """検索で確認した案件の採否評価を、この検索runに保存します。decisionはadopted・rejected・pendingのいずれか。応募提案を作らない案件はrejectedかpendingで保存します。pending（保留）は「条件が揃えば採用し得る」案件で、hold_reason_codeが必須です（applicant_profile_missing=本人プロフィールが未入力で適合を確認できない。プロフィールが入力されたら自動で再評価されます）。プロフィール未入力以外の理由で見送る案件や、プロフィールがあっても不適合な案件はrejectedにします。ai_usageはallowed/forbidden/unknown、personal_info_requiredはrequired/not_required/unknownで、本文に根拠がなければunknownにします。adoptedはcrowdworks_submit_proposalで提案済みの案件だけです。保存応答のevaluation_idが評価ID、assessment_idは検索run内の案件記録IDです。評価IDとして報告するのはevaluation_idだけです。"""

    from ..services.marketplace.crowdworks_scan_records import (
        AI_USAGE_VALUES,
        ASSESSMENT_ID_NOTE,
        DECISIONS,
        HOLD_APPLICANT_PROFILE_MISSING,
        HOLD_REASONS,
        PERSONAL_INFO_VALUES,
        applicant_profile_hash,
        has_proposal,
        record_scan_assessment,
    )

    if decision not in DECISIONS:
        return {"recorded": False, "error_code": "decision_invalid"}
    if decision == "pending":
        if hold_reason_code not in HOLD_REASONS:
            return {"recorded": False, "error_code": "hold_reason_required",
                    "allowed_hold_reason_codes": sorted(HOLD_REASONS)}
    elif hold_reason_code:
        return {"recorded": False, "error_code": "hold_reason_only_for_pending"}
    if ai_usage not in AI_USAGE_VALUES or personal_info_required not in PERSONAL_INFO_VALUES:
        return {"recorded": False, "error_code": "assessment_fields_invalid"}
    if not isinstance(reason, str) or not reason.strip() or len(reason.encode("utf-8")) > 6_000:
        return {"recorded": False, "error_code": "reason_invalid"}
    try:
        identifier = UUID(str(opportunity_id).strip())
    except (TypeError, ValueError):
        return {"recorded": False, "error_code": "opportunity_id_invalid"}
    actor = _turn_actor()
    async with _session_scope() as session:
        binding = await _scan_run(session, actor)
        if binding is None:
            return {"recorded": False, "error_code": "scan_run_required"}
        row = await session.get(EngagementOpportunity, identifier)
        if (row is None or str(row.owner_user_id) != str(actor["id"])
                or row.connection_id != binding[1]):
            return {"recorded": False, "error_code": "opportunity_not_found"}
        proposed = await has_proposal(session, identifier)
        if decision == "adopted" and not proposed:
            return {"recorded": False, "error_code": "adopted_requires_proposal"}
        if decision in {"rejected", "pending"} and proposed:
            return {"recorded": False, "error_code": "opportunity_already_proposed"}
        if decision == "pending" and hold_reason_code == HOLD_APPLICANT_PROFILE_MISSING:
            # 理由の申告を、決定的に確かめる。プロフィールがあるなら、それを使って適合を判断する。
            if await applicant_profile_hash(session, actor["id"]):
                return {"recorded": False, "error_code": "hold_reason_not_applicable",
                        "message": "応募者プロフィールは入力済みです。crowdworks_profile で内容を確認し、採否を判断してください。"}
        evaluation_id = None
        if decision == "adopted":
            evaluation_id = (row.metadata_json or {}).get("latest_evaluation_id")
        item = await record_scan_assessment(
            session, run_id=binding[0], owner_user_id=actor["id"], connection_id=binding[1],
            opportunity=row, decision=decision, reason=reason, ai_usage=ai_usage,
            required_materials=required_materials or [], personal_info_required=personal_info_required,
            personal_info_items=personal_info_items or [], evaluation_id=evaluation_id,
            create_evaluation=evaluation_id is None, hold_reason_code=hold_reason_code,
        )
        result = {
            "recorded": True,
            "assessment_id": str(item.id),
            "run_id": str(binding[0]),
            "opportunity_id": str(identifier),
            "decision": item.decision,
            "reason_code": item.reason_code,
            "ai_usage": item.ai_usage,
            "evaluation_id": str(item.evaluation_id) if item.evaluation_id else None,
            "id_note": ASSESSMENT_ID_NOTE,
        }
        await session.commit()
        return result


@tool
async def crowdworks_profile() -> dict[str, Any]:
    """応募者について申告済みの能力と対応条件を返します。"""

    actor = _turn_actor()
    async with _session_scope() as session:
        return await get_crowdworks_applicant_profile(session, actor["id"])


@tool
async def crowdworks_submit_proposal(
    opportunity_id: str,
    estimated_effort_hours: float,
    estimated_revenue_yen: float,
    estimated_cost_yen: float,
    fit: str,
    ai_completable: bool,
    profile_conditions_met: bool,
    message: str,
    offered_price_yen: float,
    delivery_estimate: str,
    clarification_questions: list[str],
    idempotency_key: str,
    requirement_findings: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """応募案を保存します。requirement_findingsはitem、severity、category、evidenceを持ち、evidenceは募集本文の引用か「記載なし」です。clarifiableのitemは確認質問と一致させてください。"""

    if ai_completable is not True:
        return {"accepted": False, "reason_code": "not_ai_completable"}
    if profile_conditions_met is not True:
        return {"accepted": False, "reason_code": "profile_conditions_unmet"}
    try:
        identifier = UUID(str(opportunity_id).strip())
    except (TypeError, ValueError):
        return {"accepted": False, "reason_code": "opportunity_id_invalid"}
    if (
        not isinstance(message, str)
        or not message.strip()
        or len(message.encode("utf-8")) > 20_000
        or not isinstance(delivery_estimate, str)
        or not delivery_estimate.strip()
        or len(delivery_estimate.encode("utf-8")) > 2_000
        or not isinstance(idempotency_key, str)
        or not idempotency_key.strip()
        or len(idempotency_key.encode("utf-8")) > 255
        or not isinstance(fit, str)
        or not fit.strip()
        or not isinstance(clarification_questions, list)
        or any(not isinstance(question, str) or not question.strip() for question in clarification_questions)
    ):
        return {"accepted": False, "reason_code": "invalid_proposal_input"}
    message = message.strip()
    delivery_estimate = delivery_estimate.strip()
    fit = fit.strip()
    questions = [question.strip() for question in clarification_questions]
    if questions:
        # The tool writes the questions itself: the QA and Action gates need
        # each one verbatim, and a body that repeats one is a duplicate.
        message = "\n".join([message, "", "確認したい点", *(f"・{question}" for question in questions)])
    question_code = _question_reason(message, questions)
    if question_code is not None:
        return {"accepted": False, "reason_code": question_code}
    numeric_values = (
        estimated_effort_hours,
        estimated_revenue_yen,
        estimated_cost_yen,
        offered_price_yen,
    )
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        for value in numeric_values
    ):
        return {"accepted": False, "reason_code": "below_profit_threshold"}
    effort = float(estimated_effort_hours)
    revenue = float(estimated_revenue_yen)
    cost = float(estimated_cost_yen)
    offered_price = float(offered_price_yen)
    if effort <= 0 or revenue < 0 or cost < 0 or offered_price < 0:
        return {"accepted": False, "reason_code": "below_profit_threshold"}

    actor = _turn_actor()
    project_id = _effective_project_id(None)
    config = _turn_config()
    async with _session_scope() as session:
        scope = await _resolve_scope(session, actor, project_id, config)
        if scope.connection is None:
            return {"accepted": False, "reason_code": "crowdworks_connection_unavailable"}
        row = await _load_opportunity(session, actor, scope, identifier)
        if row is None:
            return {"accepted": False, "reason_code": "opportunity_not_found"}
        from ..services.marketplace.crowdworks_scan_records import detail_section, listing_conditions
        if listing_conditions(detail_section(row.source_text))["ai_usage"] == "forbidden":
            await _record_proposal_assessment(session, actor, row, "rejected",
                "案件本文でAI利用が禁止されているため応募しない。", reason_code="ai_use_forbidden")
            return {"accepted": False, "reason_code": "ai_use_forbidden"}
        findings = (
            normalize_evaluation_requirement_findings(requirement_findings, row.source_text)
            if requirement_findings is not None else list(questions)
        )
        requirements = classify_missing_requirements(findings, brief_text=row.source_text)
        if requirements["invalid_count"]:
            return {"accepted": False, "reason_code": "invalid_requirement_findings"}
        if requirements["clarifiable"] != questions:
            return {"accepted": False, "reason_code": "requirement_questions_mismatch"}
        existing_action = await _find_existing_action(
            session,
            actor=actor,
            project_id=project_id,
            idempotency_key=idempotency_key.strip(),
        )
        if existing_action is not None:
            return await _idempotent_action_result(
                session,
                existing_action,
                scope=scope,
                opportunity_id=identifier,
                message=message,
                effort=effort,
                revenue=revenue,
                cost=cost,
                fit=fit,
                offered_price=offered_price,
                delivery_estimate=delivery_estimate,
                findings=findings,
            )
        if await _has_draft_or_action(session, identifier):
            return {"accepted": False, "reason_code": "already_has_draft_or_action"}

        snapshot = row.source_snapshot_json if isinstance(row.source_snapshot_json, dict) else {}
        saved_deadline = snapshot.get("deadline_at")
        if not isinstance(saved_deadline, str) or not saved_deadline.strip():
            return {"accepted": False, "reason_code": "deadline_not_open"}
        deadline_at, deadline_status = crowdworks_deadline(
            source_snapshot={**snapshot, "deadline_at": saved_deadline},
            source_text=row.source_text,
            captured_at=row.created_at,
        )
        if deadline_status != "open" or deadline_at is None:
            return {"accepted": False, "reason_code": "deadline_not_open"}
        if (
            snapshot.get("detail_capture_status") != "complete"
            or crowdworks_brief_status(snapshot, row.source_text) != "complete"
        ):
            return {"accepted": False, "reason_code": "detail_not_captured"}

        policy = scope.policy
        if policy is None:
            return {"accepted": False, "reason_code": "daily_limit_reached"}
        profit = revenue - cost
        if (
            profit < float(policy.min_expected_profit)
            or profit / effort < float(policy.min_profit_per_hour)
        ):
            return {"accepted": False, "reason_code": "below_profit_threshold"}
        if not await _check_proposal_capacity(session, scope):
            return {"accepted": False, "reason_code": "daily_limit_reached"}
        pins = await _load_turn_pins(session)
        if pins is None:
            return {"accepted": False, "reason_code": "application_qa_unavailable"}

        evaluation_result = await scope.operations.create_evaluation(
            session,
            actor,
            identifier,
            estimated_effort_hours=effort,
            estimated_cost=cost,
            estimated_revenue=revenue,
            # Evaluation.fit is a 32-byte label; the Agent's reasoning is the summary.
            fit="AI完結",
            risks=[],
            missing_requirements=findings,
            summary=fit,
        )
        evaluation_id = UUID(str(evaluation_result["id"]))
        evaluation = await session.get(OpportunityEvaluation, evaluation_id)
        if evaluation is None:
            return {"accepted": False, "reason_code": "evaluation_unavailable"}
        workflow = CrowdWorksExecutionService(config=config, operations=scope.operations)
        qa = await application_copy_qa(
            workflow,
            row=row,
            evaluation=evaluation,
            clarification_questions=requirements["clarifiable"],
            message=message,
            offered_price=offered_price,
            currency=CURRENCY,
            delivery_estimate=delivery_estimate,
            artifact_version_ids=[],
            owner_user_id=str(actor["id"]),
            project_id=project_id,
            policy=policy,
            pins=pins,
            applicant_profile=await get_crowdworks_applicant_profile(session, str(actor["id"])),
        )
        if qa.get("status") != "passed":
            metadata = dict(row.metadata_json or {})
            metadata.update({
                "latest_evaluation_id": str(evaluation.id),
                "workflow_stage": "EVALUATED",
                "evaluation_requirements_schema_version": 1,
                "expected_profit": profit,
                "expected_profit_per_hour": profit / effort,
                "application_qa_status": qa.get("status") or "unavailable",
                "application_qa": qa,
                "screening_status": (
                    "application_qa_failed"
                    if qa.get("status") == "failed"
                    else "application_qa_unavailable"
                ),
                "crowdworks_draft_reason_code": "application_qa_failed",
            })
            row.metadata_json = metadata
            await session.commit()
            return {
                "accepted": False,
                "reason_code": "application_qa_failed" if qa.get("status") == "failed" else "application_qa_unavailable",
            }

        draft_result = await scope.operations.create_draft(
            session,
            actor,
            identifier,
            message=message,
            offered_price=offered_price,
            currency=CURRENCY,
            delivery_estimate=delivery_estimate,
            artifact_version_ids=[],
        )
        draft_id = UUID(str(draft_result["id"]))
        draft = await session.get(ApplicationDraft, draft_id)
        if draft is None or str(draft.draft_hash) != str(qa.get("draft_hash") or ""):
            return {"accepted": False, "reason_code": "application_qa_binding_mismatch"}
        qa = {
            **qa,
            "status": "passed",
            "draft_persisted": True,
            "draft_id": str(draft.id),
            "draft_version": int(draft.version),
            "draft_hash": str(draft.draft_hash),
            "evaluation_id": str(evaluation.id),
            "clarification_questions_hash": sha256_json(requirements["clarifiable"]),
        }
        metadata = dict(row.metadata_json or {})
        metadata.update({
            "latest_evaluation_id": str(evaluation.id),
            "workflow_stage": "EVALUATED",
            "evaluation_requirements_schema_version": 1,
            "expected_profit": profit,
            "expected_profit_per_hour": profit / effort,
            "estimated_effort_hours": effort,
            "estimated_revenue_yen": revenue,
            "estimated_cost_yen": cost,
            "screening_status": "application_preparing",
            "application_clarification_questions": requirements["clarifiable"],
            "application_draft_id": str(draft.id),
            "application_draft_version": int(draft.version),
            "application_draft_hash": str(draft.draft_hash),
            "application_qa_status": "passed",
            "application_qa": qa,
            "crowdworks_application_qa_failure_code_counts": {},
            "crowdworks_application_qa_retry_after": None,
        })
        row.metadata_json = metadata
        await session.commit()
        try:
            origin_run, origin = await _proposal_origin(session, actor, project_id)
            action = await scope.operations.create_action(
                session,
                actor,
                connection_id=scope.connection.id,
                application_draft_id=draft.id,
                idempotency_key=idempotency_key.strip(),
                **origin,
            )
        except OperationsConflictError:
            return {"accepted": False, "reason_code": "proposal_blocked"}
        if action.get("status") != "proposed":
            return {"accepted": False, "reason_code": "proposal_not_pending"}
        action_id = str(action.get("id") or "")
        if not action_id:
            return {"accepted": False, "reason_code": "proposal_not_pending"}
        if origin_run is not None:
            origin_run.status = "succeeded"
            origin_run.ended_at = datetime.utcnow()
        metadata = dict(row.metadata_json or {})
        metadata.update({
            "workflow_stage": "APPLICATION_PROPOSED",
            "external_action_id": action_id,
            "external_action_status": "proposed",
            "screening_status": "decision_ready",
            "screening_reason": "AI QA通過。人間の応募判断待ち",
            "crowdworks_draft_reason_code": "proposal_created",
        })
        row.metadata_json = metadata
        await session.commit()
        await _record_proposal_assessment(session, actor, row, "adopted", fit, evaluation_id=evaluation.id)
        return {
            "accepted": True,
            "evaluation_id": str(evaluation.id),
            "draft_id": str(draft.id),
            "action_id": action_id,
            "status": "proposed",
            "summary": "利用者の承認を待ちます。応募は承認のあと、利用者が CrowdWorks で行います。",
        }


for _parameter in crowdworks_submit_proposal.parameters:
    if _parameter.name == "requirement_findings":
        _parameter.schema = {
            "type": "array", "items": {
                "type": "object",
                "properties": {
                    "item": {"type": "string"},
                    "severity": {"type": "string", "enum": ["blocking", "clarifiable"]},
                    "category": {"type": "string", "enum": ["work_scope", "reference_information", "deliverable_format", "completion_criteria", "feasibility", "other"]},
                    "evidence": {"type": "string"},
                },
                "required": ["item", "severity", "category", "evidence"],
                "additionalProperties": False,
            },
        }

_ASSESSMENT_ENUMS = {
    "decision": ["adopted", "rejected"],
    "ai_usage": ["allowed", "forbidden", "unknown"],
    "personal_info_required": ["required", "not_required", "unknown"],
}
for _parameter in crowdworks_record_assessment.parameters:
    if _parameter.name in _ASSESSMENT_ENUMS:
        _parameter.schema = {"type": "string", "enum": _ASSESSMENT_ENUMS[_parameter.name]}

CROWDWORKS_AGENT_TOOL_DEFINITIONS = (
    crowdworks_list_jobs,
    crowdworks_candidates,
    crowdworks_read_job,
    crowdworks_profile,
    crowdworks_record_assessment,
    crowdworks_submit_proposal,
)
CROWDWORKS_AGENT_TOOL_NAMES = frozenset(
    definition.name for definition in CROWDWORKS_AGENT_TOOL_DEFINITIONS
)
