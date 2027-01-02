"""Read-only MediaOps Calendar projection.

Calendar entries are assembled from the existing Persona, research,
generation, content and publication tables; this service keeps no second
source of truth.  Every query is scoped through the same owner/project ACL
boundary used by the mutation services, and provider payloads are never
returned.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select

from ..memory.models.media_operations import Persona, PersonaRevision
from ..memory.models.media_operations_content import (
    ContentVariant,
    ContentVariantRevision,
    QAAssessment,
    RightsAssessment,
)
from ..memory.models.media_operations_generation import (
    GenerationRun,
)
from ..memory.models.media_operations_research import (
    ContentItem,
    EditorialProgram,
    ResearchRoutine,
    ResearchRun,
)
from ..memory.models.media_operations_setup import PlatformAccount, PlatformAccountRevision
from ..memory.models.operations import ExternalAction, ExternalActionAttempt, ExternalActionReceipt
from .media_operations_content_service import MediaOperationsContentService
from .media_operations_service import (
    MediaOperationsValidationError,
    _as_uuid,
    _bounded_page,
)


_MEDIA_ACTION_TYPES = frozenset(
    {
        "media.publish_content",
        "media.update_content",
        "media.delete_content",
        "media.release_product",
    }
)


def _parse_datetime(value: Any) -> datetime | None:
    """Parse a persisted or payload datetime as a naive UTC datetime."""

    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    # The metrics write path already applies a much tighter bound.  Keep this
    # guard for legacy rows so an old malformed row cannot poison a summary.
    if abs(number) > 1_000_000_000_000:
        return None
    return value


def _bounded_text(value: Any, *, limit: int = 500) -> str | None:
    """Return a bounded human-readable string for calendar summaries."""

    if not isinstance(value, str):
        return None
    rendered = value.strip()
    if not rendered:
        return None
    return rendered[:limit]


def _variant_caption(payload: Any) -> str | None:
    """Extract only editorial caption-like fields from a variant payload."""

    if not isinstance(payload, Mapping):
        return None
    for key in ("caption", "summary", "description", "text", "body"):
        value = _bounded_text(payload.get(key))
        if value:
            return value
    return None


def _media_readiness(row: Any | None) -> dict[str, Any]:
    """Project media readiness without exposing generation/provider payloads."""

    if row is None:
        return {"status": "unknown", "ready": False, "output_count": 0}
    refs = getattr(row, "generation_output_refs_json", None)
    if refs is None:
        refs = getattr(row, "generation_output_refs", None)
    if isinstance(refs, (list, tuple, set)):
        count = sum(1 for item in refs if item not in (None, ""))
    else:
        count = 0
    payload = getattr(row, "payload_json", None)
    if count == 0 and isinstance(payload, Mapping):
        # Only count explicit opaque output/reference fields.  Arbitrary
        # provider payloads are not interpreted as readiness signals.
        for key in ("generation_output_refs", "output_refs", "asset_refs", "media_refs"):
            candidate = payload.get(key)
            if isinstance(candidate, (list, tuple, set)):
                count = sum(1 for item in candidate if item not in (None, ""))
                if count:
                    break
    if count:
        return {"status": "ready", "ready": True, "output_count": count}
    return {"status": "missing", "ready": False, "output_count": 0}


def _safe_account_projection(account: Any | None, revision: Any | None = None) -> dict[str, Any] | None:
    """Project a PlatformAccount target without credential or remote payloads."""

    if account is None:
        return None
    result: dict[str, Any] = {
        "id": str(getattr(account, "id", "")),
        "platform": getattr(account, "platform", None),
        "account_ref": getattr(account, "account_ref", None),
        "status": getattr(account, "status", "unknown"),
    }
    if revision is not None:
        result.update(
            {
                "revision_id": str(getattr(revision, "id", "")),
                "revision_version": int(getattr(revision, "version", 0) or 0),
                "credential_status": getattr(revision, "credential_status", "unknown"),
                "publish_capability": getattr(revision, "publish_capability", "unknown"),
                "media_capability": getattr(revision, "media_capability", "unknown"),
                "analytics_capability": getattr(revision, "analytics_capability", "unknown"),
            }
        )
    return result


def _safe_receipt_projection(receipt: Any | None) -> dict[str, Any] | None:
    if receipt is None:
        return None
    return {
        "id": str(getattr(receipt, "id", "")),
        "action_id": str(getattr(receipt, "action_id", "")),
        "action_version": int(getattr(receipt, "action_version", 1) or 1),
        "confirmation_level": getattr(receipt, "confirmation_level", None),
        "remote_status": getattr(receipt, "remote_status", None),
        "provider_observed_at": _iso(_parse_datetime(getattr(receipt, "provider_observed_at", None))),
        "created_at": _iso(_parse_datetime(getattr(receipt, "created_at", None))),
    }


class MediaOperationsOverviewService(MediaOperationsContentService):
    """ACL-scoped, read-only projections for the primary MediaOps UI."""

    async def _rows(
        self,
        session: Any,
        actor: Any,
        model: Any,
        *,
        project_id: UUID | None,
        limit: int | None,
        order_column: Any | None = None,
    ) -> list[Any]:
        if model is ExternalActionAttempt:
            action_scope = await self._scope_condition(
                session,
                actor,
                ExternalAction,
                project_id=project_id,
            )
            visible_action_ids = select(ExternalAction.id).where(
                action_scope,
                ExternalAction.owner_user_id == ExternalActionAttempt.owner_user_id,
            )
            condition = ExternalActionAttempt.action_id.in_(visible_action_ids)
        elif model is ExternalActionReceipt:
            action_scope = await self._scope_condition(
                session,
                actor,
                ExternalAction,
                project_id=project_id,
            )
            visible_action_ids = select(ExternalAction.id).where(
                action_scope,
                ExternalAction.owner_user_id == ExternalActionReceipt.owner_user_id,
            )
            condition = ExternalActionReceipt.action_id.in_(visible_action_ids)
        else:
            condition = await self._scope_condition(
                session,
                actor,
                model,
                project_id=project_id,
            )
        statement = select(model).where(condition)
        if order_column is not None:
            statement = statement.order_by(order_column.desc(), model.id.desc())
        else:
            statement = statement.order_by(model.id.desc())
        if limit is not None:
            statement = statement.limit(limit)
        return await self._scalars(session, statement)

    @staticmethod
    def _within(value: datetime | None, start: datetime | None, end: datetime | None) -> bool:
        if value is None:
            return False
        return (start is None or value >= start) and (end is None or value <= end)

    @staticmethod
    def _scheduled_at(row: Any) -> datetime | None:
        payload = getattr(row, "payload_json", None)
        if not isinstance(payload, Mapping):
            return None
        for key in ("scheduled_at", "schedule_at", "scheduled_time"):
            parsed = _parse_datetime(payload.get(key))
            if parsed is not None:
                return parsed
        return None

    async def _persona_labels(
        self,
        session: Any,
        actor: Any,
        *,
        project_id: UUID | None,
        persona_ids: set[UUID],
    ) -> dict[UUID, str]:
        if not persona_ids:
            return {}
        condition = await self._scope_condition(
            session,
            actor,
            Persona,
            project_id=project_id,
        )
        rows = await self._scalars(
            session,
            select(Persona).where(condition, Persona.id.in_(persona_ids)),
        )
        # PersonaRevision carries its own owner/project ACL columns.  Do not
        # query it by id alone: a caller can otherwise supply a revision UUID
        # from another project and have its display label projected into an
        # otherwise authorized calendar/results response.
        revision_condition = await self._scope_condition(
            session,
            actor,
            PersonaRevision,
            project_id=project_id,
        )
        revision_targets = [
            PersonaRevision.persona_id.in_([row.id for row in rows])
            if rows
            else PersonaRevision.persona_id.is_(None),
            PersonaRevision.id.in_(persona_ids),
        ]
        revisions = await self._scalars(
            session,
            select(PersonaRevision)
            .where(revision_condition, or_(*revision_targets))
            .order_by(PersonaRevision.persona_id.asc(), PersonaRevision.version.desc()),
        )
        if not rows and revisions:
            persona_ids_from_revisions = {revision.persona_id for revision in revisions}
            rows = await self._scalars(
                session,
                select(Persona).where(condition, Persona.id.in_(persona_ids_from_revisions)),
            )
        latest: dict[UUID, PersonaRevision] = {}
        for revision in revisions:
            latest.setdefault(revision.persona_id, revision)
        labels = {
            row.id: (latest.get(row.id).display_name if latest.get(row.id) else "Persona")
            for row in rows
        }
        # Variant events carry a PersonaRevision reference while editorial
        # events carry the stable Persona reference.  Return both keys so the
        # public projection can resolve either without exposing internals.
        for revision in revisions:
            persona = labels.get(revision.persona_id)
            if persona:
                labels[revision.id] = persona
        return labels

    async def get_calendar(
        self,
        session: Any | None = None,
        actor: Any | None = None,
        *,
        project_id: UUID | str | None = None,
        start: Any = None,
        end: Any = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        session = self._resolve_session(session)
        if actor is None:
            raise MediaOperationsValidationError("actor is required")
        project_uuid = _as_uuid(project_id, "project_id", required=False)
        page_limit, page_offset = _bounded_page(limit, offset)
        start_dt = _parse_datetime(start)
        end_dt = _parse_datetime(end)
        if start not in (None, "") and start_dt is None:
            raise MediaOperationsValidationError("start must be an ISO datetime")
        if end not in (None, "") and end_dt is None:
            raise MediaOperationsValidationError("end must be an ISO datetime")
        if start_dt is not None and end_dt is not None and end_dt < start_dt:
            raise MediaOperationsValidationError("end must be after start")

        # A bounded default window keeps the projection useful without making
        # a full historical scan.  Explicit windows are respected exactly.
        now = datetime.utcnow()
        start_dt = start_dt if start_dt is not None else now - timedelta(days=30)
        end_dt = end_dt if end_dt is not None else now + timedelta(days=90)
        fetch_limit = min(1000, max(200, (page_limit + page_offset) * 4))
        events: list[dict[str, Any]] = []
        persona_ids: set[UUID] = set()

        variants = await self._rows(
            session,
            actor,
            ContentVariantRevision,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=ContentVariantRevision.created_at,
        )
        latest_variant_ids: set[UUID] = set()
        for row in variants:
            if row.content_variant_id in latest_variant_ids:
                continue
            latest_variant_ids.add(row.content_variant_id)
            when = self._scheduled_at(row) or _parse_datetime(row.created_at)
            if not self._within(when, start_dt, end_dt):
                continue
            persona_ids.add(row.persona_revision_id)
            has_schedule = self._scheduled_at(row) is not None
            events.append(
                {
                    "id": str(row.id),
                    "source": "content_variant",
                    "kind": "publication" if has_schedule else "editorial_draft",
                    "title": f"{row.platform} コンテンツ",
                    "starts_at": _iso(when),
                    "ends_at": None,
                    "status": "scheduled" if has_schedule else "draft",
                    "platform": row.platform,
                    "persona_ref": str(row.persona_revision_id),
                    "requires_human_action": not has_schedule,
                    "reference": {"type": "content_variant_revision", "id": str(row.id)},
                }
            )

        actions = await self._rows(
            session,
            actor,
            ExternalAction,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=ExternalAction.created_at,
        )
        for row in actions:
            if row.action_type not in _MEDIA_ACTION_TYPES:
                continue
            when = self._scheduled_at(row) or _parse_datetime(row.created_at)
            if not self._within(when, start_dt, end_dt):
                continue
            if getattr(row, "persona_revision_id", None):
                try:
                    persona_ids.add(UUID(str(row.persona_revision_id)))
                except (TypeError, ValueError):
                    pass
            events.append(
                {
                    "id": str(row.id),
                    "source": "publication_action",
                    "kind": "publication",
                    "title": row.action_type.replace("media.", "").replace("_", " "),
                    "starts_at": _iso(when),
                    "ends_at": None,
                    "status": row.status,
                    "platform": getattr(row, "platform", None),
                    "persona_ref": str(row.persona_revision_id) if getattr(row, "persona_revision_id", None) else None,
                    "requires_human_action": row.status in {"proposed", "pending", "approved", "uncertain"},
                    "reference": {"type": "external_action", "id": str(row.id)},
                }
            )

        generation_runs = await self._rows(
            session,
            actor,
            GenerationRun,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=GenerationRun.created_at,
        )
        for row in generation_runs:
            when = _parse_datetime(row.started_at) or _parse_datetime(row.created_at)
            if not self._within(when, start_dt, end_dt):
                continue
            events.append(
                {
                    "id": str(row.id),
                    "source": "generation_run",
                    "kind": "generation",
                    "title": "生成ラン",
                    "starts_at": _iso(when),
                    "ends_at": _iso(_parse_datetime(row.finished_at)),
                    "status": row.status,
                    "platform": None,
                    "persona_ref": None,
                    "requires_human_action": row.status in {"failed", "uncertain", "output_pending"},
                    "reference": {"type": "generation_run", "id": str(row.id)},
                }
            )

        for model, kind, title, source, status_getter, human_statuses in (
            (ResearchRun, "research", "調査ラン", "research_run", lambda row: "recorded", frozenset()),
            (ContentItem, "editorial_draft", "コンテンツ案", "content_item", lambda row: "draft", frozenset({"draft"})),
            (ResearchRoutine, "research", "調査ルーチン", "research_routine", lambda row: "configured", frozenset()),
            (EditorialProgram, "editorial_draft", "編集プログラム", "editorial_program", lambda row: "configured", frozenset()),
        ):
            rows = await self._rows(
                session,
                actor,
                model,
                project_id=project_uuid,
                limit=fetch_limit,
                order_column=model.created_at,
            )
            for row in rows:
                when = _parse_datetime(getattr(row, "created_at", None))
                if not self._within(when, start_dt, end_dt):
                    continue
                if model is EditorialProgram:
                    persona_ids.add(row.persona_id)
                events.append(
                    {
                        "id": str(row.id),
                        "source": source,
                        "kind": kind,
                        "title": getattr(row, "title", None) or getattr(row, "name", None) or title,
                        "starts_at": _iso(when),
                        "ends_at": None,
                        "status": status_getter(row),
                        "platform": None,
                        "persona_ref": str(row.persona_id) if getattr(row, "persona_id", None) else None,
                        "requires_human_action": status_getter(row) in human_statuses,
                        "reference": {"type": source, "id": str(row.id)},
                    }
                )

        for model, kind, title, source in (
            (QAAssessment, "review", "QAレビュー", "qa_assessment"),
            (RightsAssessment, "review", "Rightsレビュー", "rights_assessment"),
        ):
            rows = await self._rows(
                session,
                actor,
                model,
                project_id=project_uuid,
                limit=fetch_limit,
                order_column=model.created_at,
            )
            for row in rows:
                when = _parse_datetime(getattr(row, "created_at", None))
                if not self._within(when, start_dt, end_dt):
                    continue
                result = str(getattr(row, "result", getattr(row, "status", "review_required")))
                events.append(
                    {
                        "id": str(row.id),
                        "source": source,
                        "kind": kind,
                        "title": title,
                        "starts_at": _iso(when),
                        "ends_at": None,
                        "status": result,
                        "platform": None,
                        "persona_ref": None,
                        "requires_human_action": result in {"failed", "blocked", "review_required", "pending_review"},
                        "reference": {"type": source, "id": str(row.id)},
                    }
                )

        # Hydrate each calendar entry from the authorized FK graph.  The
        # source ledgers remain append-only; this is a read-only projection
        # that adds account/content/review/approval/execution context without
        # returning raw variant or provider payloads.
        variant_stable_rows = await self._rows(
            session,
            actor,
            ContentVariant,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=ContentVariant.created_at,
        )
        variant_by_id = {str(getattr(row, "id", "")): row for row in variant_stable_rows}
        variant_revision_by_id = {
            str(getattr(row, "id", "")): row for row in variants
        }
        content_ids = {
            str(getattr(row, "content_item_id", ""))
            for row in variants
            if getattr(row, "content_item_id", None) is not None
        }
        content_ids.update(
            str(getattr(row, "content_item_id", ""))
            for row in variant_stable_rows
            if getattr(row, "content_item_id", None) is not None
        )
        content_rows = await self._rows(
            session,
            actor,
            ContentItem,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=ContentItem.created_at,
        )
        content_by_id = {
            str(getattr(row, "id", "")): row
            for row in content_rows
            if str(getattr(row, "id", "")) in content_ids
        }
        account_ids = {
            str(getattr(row, "platform_account_id", ""))
            for row in variants
            if getattr(row, "platform_account_id", None) is not None
        }
        account_ids.update(
            str(getattr(row, "platform_account_id", ""))
            for row in actions
            if getattr(row, "platform_account_id", None) is not None
        )
        account_rows = await self._rows(
            session,
            actor,
            PlatformAccount,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=PlatformAccount.created_at,
        )
        account_by_id = {
            str(getattr(row, "id", "")): row
            for row in account_rows
            if str(getattr(row, "id", "")) in account_ids
        }
        account_revision_rows = await self._rows(
            session,
            actor,
            PlatformAccountRevision,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=PlatformAccountRevision.created_at,
        )
        account_revision_by_id = {
            str(getattr(row, "id", "")): row for row in account_revision_rows
        }
        latest_account_revision: dict[str, Any] = {}
        for row in sorted(
            account_revision_rows,
            key=lambda item: (
                int(getattr(item, "version", 0) or 0),
                str(getattr(item, "created_at", "") or ""),
            ),
            reverse=True,
        ):
            latest_account_revision.setdefault(
                str(getattr(row, "platform_account_id", "")), row
            )

        variant_revision_ids = set(variant_revision_by_id)
        qa_rows = await self._rows(
            session,
            actor,
            QAAssessment,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=QAAssessment.created_at,
        )
        rights_rows = await self._rows(
            session,
            actor,
            RightsAssessment,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=RightsAssessment.created_at,
        )

        def latest_by_revision(rows_: list[Any]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for item in sorted(
                rows_,
                key=lambda row: str(getattr(row, "created_at", "") or ""),
                reverse=True,
            ):
                key = str(getattr(item, "content_variant_revision_id", ""))
                if key in variant_revision_ids:
                    result.setdefault(key, item)
            return result

        qa_by_revision = latest_by_revision(qa_rows)
        rights_by_revision = latest_by_revision(rights_rows)
        action_by_id = {str(getattr(row, "id", "")): row for row in actions}
        action_candidates: list[Any] = [
            row for row in actions if row.action_type in _MEDIA_ACTION_TYPES
        ]
        attempts = await self._rows(
            session,
            actor,
            ExternalActionAttempt,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=ExternalActionAttempt.started_at,
        )
        attempts_by_action: dict[str, list[Any]] = defaultdict(list)
        for attempt in attempts:
            attempts_by_action.setdefault(
                str(getattr(attempt, "action_id", "")), []
            ).append(attempt)
        receipts = await self._rows(
            session,
            actor,
            ExternalActionReceipt,
            project_id=project_uuid,
            limit=fetch_limit,
            order_column=ExternalActionReceipt.created_at,
        )
        receipts_by_action: dict[str, list[Any]] = defaultdict(list)
        for receipt in receipts:
            receipts_by_action.setdefault(
                str(getattr(receipt, "action_id", "")), []
            ).append(receipt)

        def action_is_coherent(action: Any) -> bool:
            """Reject media actions whose references cross the FK graph."""

            content_id = getattr(action, "content_item_id", None)
            variant_id = getattr(action, "content_variant_id", None)
            variant_revision_id = getattr(action, "content_variant_revision_id", None)
            persona_revision_id = getattr(action, "persona_revision_id", None)
            account_id = getattr(action, "platform_account_id", None)
            account_revision_id = getattr(action, "platform_account_revision_id", None)
            # Media actions must carry the complete immutable content graph;
            # a product/publication ref by itself is not enough to attribute a
            # calendar entry to a Character.
            if any(
                value is None
                for value in (
                    content_id,
                    variant_id,
                    variant_revision_id,
                    persona_revision_id,
                    account_id,
                )
            ):
                return False
            content = content_by_id.get(str(content_id))
            variant = variant_by_id.get(str(variant_id))
            variant_revision = variant_revision_by_id.get(str(variant_revision_id))
            if content is None or variant is None or variant_revision is None:
                return False
            if str(getattr(variant, "content_item_id", "")) != str(content_id):
                return False
            if str(getattr(variant_revision, "content_variant_id", "")) != str(variant_id):
                return False
            if str(getattr(variant_revision, "content_item_id", "")) != str(content_id):
                return False
            content_persona = getattr(content, "persona_revision_id", None)
            if content_persona is not None and str(content_persona) != str(persona_revision_id):
                return False
            if str(getattr(variant_revision, "persona_revision_id", "")) != str(persona_revision_id):
                return False
            if str(getattr(variant_revision, "platform_account_id", "")) != str(account_id):
                return False
            account = account_by_id.get(str(account_id))
            if account is None:
                return False
            connection_id = getattr(action, "connection_id", None)
            account_connection_id = getattr(account, "connection_id", None)
            if (
                connection_id is None
                or account_connection_id is None
                or str(connection_id) != str(account_connection_id)
            ):
                return False
            if str(getattr(account, "platform", "")) != str(getattr(action, "platform", "")):
                return False
            if account_revision_id is not None:
                account_revision = account_revision_by_id.get(str(account_revision_id))
                if account_revision is None or str(getattr(account_revision, "platform_account_id", "")) != str(account_id):
                    return False
            variant_platform = getattr(variant_revision, "platform", None)
            if variant_platform is not None and str(variant_platform) != str(getattr(action, "platform", "")):
                return False
            return True

        # Remove malformed media action entries before enriching the events;
        # engagement actions are not admitted by the media action allow-list
        # above and remain outside this calendar projection.
        coherent_action_ids = {
            str(getattr(action, "id", ""))
            for action in action_candidates
            if action_is_coherent(action)
        }
        events = [
            event
            for event in events
            if event.get("source") != "publication_action"
            or str(event.get("id")) in coherent_action_ids
        ]

        def matching_action(event: dict[str, Any]) -> Any | None:
            if event.get("source") == "publication_action":
                return action_by_id.get(str(event.get("id")))
            reference = event.get("reference") or {}
            variant_revision_id = str(reference.get("id", "")) if reference.get("type") == "content_variant_revision" else ""
            for action in action_candidates:
                if str(getattr(action, "content_variant_revision_id", "")) == variant_revision_id:
                    return action
            return None

        def related_variant(event: dict[str, Any]) -> Any | None:
            reference = event.get("reference") or {}
            if reference.get("type") == "content_variant_revision":
                return variant_revision_by_id.get(str(reference.get("id")))
            action = matching_action(event)
            if action is not None:
                return variant_revision_by_id.get(str(getattr(action, "content_variant_revision_id", "")))
            return None

        # Populate safe contextual fields for every event.  Generic research
        # and review events intentionally retain null context.
        for event in events:
            variant_revision = related_variant(event)
            action = matching_action(event)
            content_id = getattr(variant_revision, "content_item_id", None) if variant_revision is not None else None
            if content_id is None and action is not None:
                content_id = getattr(action, "content_item_id", None)
            content = content_by_id.get(str(content_id)) if content_id is not None else None
            account_id = getattr(variant_revision, "platform_account_id", None) if variant_revision is not None else None
            if account_id is None and action is not None:
                account_id = getattr(action, "platform_account_id", None)
            account = account_by_id.get(str(account_id)) if account_id is not None else None
            account_revision_id = getattr(variant_revision, "platform_account_revision_id", None) if variant_revision is not None else None
            if account_revision_id is None and action is not None:
                account_revision_id = getattr(action, "platform_account_revision_id", None)
            account_revision = account_revision_by_id.get(str(account_revision_id)) if account_revision_id is not None else None
            if account_revision is None and account is not None:
                account_revision = latest_account_revision.get(str(getattr(account, "id", "")))
            caption = _variant_caption(getattr(variant_revision, "payload_json", None)) if variant_revision is not None else None
            title = _bounded_text(getattr(content, "title", None)) if content is not None else None
            brief = _bounded_text(getattr(content, "brief", None)) if content is not None else None
            summary_parts = [part for part in (title, caption or brief) if part]
            if summary_parts:
                event["content_summary"] = " — ".join(summary_parts)[:1000]
            event["target_account"] = _safe_account_projection(account, account_revision)
            event["media_readiness"] = _media_readiness(variant_revision)
            event["qa_status"] = (
                str(getattr(qa_by_revision.get(str(getattr(variant_revision, "id", ""))), "result", "review_required"))
                if variant_revision is not None
                else None
            )
            event["rights_status"] = (
                str(getattr(rights_by_revision.get(str(getattr(variant_revision, "id", ""))), "result", "review_required"))
                if variant_revision is not None
                else None
            )
            event["approval_status"] = str(getattr(action, "status", "not_requested")) if action is not None else "not_requested"
            attempts_for_action = attempts_by_action.get(str(getattr(action, "id", "")), []) if action is not None else []
            latest_attempt = attempts_for_action[0] if attempts_for_action else None
            event["execution_status"] = str(getattr(latest_attempt, "status", "not_started")) if latest_attempt is not None else "not_started"
            receipts_for_action = receipts_by_action.get(str(getattr(action, "id", "")), []) if action is not None else []
            latest_receipt = receipts_for_action[0] if receipts_for_action else None
            event["receipt_status"] = (
                str(getattr(latest_receipt, "remote_status", None) or getattr(latest_receipt, "confirmation_level", "received"))
                if latest_receipt is not None
                else "none"
            )
            event["receipt"] = _safe_receipt_projection(latest_receipt)

        labels = await self._persona_labels(
            session,
            actor,
            project_id=project_uuid,
            persona_ids=persona_ids,
        )
        for event in events:
            raw = event.get("persona_ref")
            try:
                event["persona_label"] = labels.get(UUID(str(raw))) if raw else None
            except (TypeError, ValueError):
                event["persona_label"] = None
            event["character"] = event.get("persona_label")
            event.pop("persona_ref", None)

        events.sort(key=lambda item: (item.get("starts_at") or "", item.get("id") or ""), reverse=False)
        visible = events[page_offset : page_offset + page_limit]
        return {
            "start": _iso(start_dt),
            "end": _iso(end_dt),
            "items": visible,
            "total": len(events),
            "has_more": page_offset + page_limit < len(events),
        }


__all__ = ["MediaOperationsOverviewService"]
