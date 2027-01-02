"""タスクのCRUD・割り当て・スケジュール関連ツール。"""

from __future__ import annotations

from datetime import datetime, timezone
from difflib import SequenceMatcher
import json
import re
from typing import Any, Optional, Sequence
import unicodedata
from uuid import UUID

from ...tools.core import tool
from ...services.agent_run_service import get_current_agent_run_id
from . import task_create_idempotency as idempotency

from ...services.task_management._shared import localize_record_times
from ...task_time import DEFAULT_TASK_TIMEZONE
from .common import (
    TaskToolInputError,
    _run_async,
    _normalize_task_schedule_inputs,
    _resolve_actor_and_project,
    _parse_ids,
    _parse_optional_uuid,
    _json as _base_json,
)


def _json(data: Any) -> str:
    return _base_json(localize_record_times(data))


_PARENT_TASK_ID_UNSET = object()
_DUPLICATE_CLOSED_STATUSES = frozenset({"closed", "done", "cancelled", "canceled"})
_DUPLICATE_SIMILARITY_THRESHOLD = 0.85


def _normalize_duplicate_title(title: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(title or "")).casefold()
    return re.sub(r"[\s\W_]+", "", normalized)


def _duplicate_date_prefix(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, str):
        text = value.strip()
        if len(text) >= 10:
            return text[:10]
    return None


def _find_likely_duplicate_tasks(
    candidates: Sequence[dict[str, Any]],
    *,
    title: str,
    start_at: Any,
    end_at: Any,
) -> list[dict[str, Any]]:
    """Return incomplete candidate tasks likely duplicating the requested task."""
    _ = end_at
    target_norm = _normalize_duplicate_title(title)
    if not target_norm:
        return []
    target_date = _duplicate_date_prefix(start_at)
    likely: list[dict[str, Any]] = []
    for candidate in candidates or ():
        if not isinstance(candidate, dict):
            continue
        status = str(candidate.get("status") or "").strip().casefold()
        if status in _DUPLICATE_CLOSED_STATUSES:
            continue
        cand_norm = _normalize_duplicate_title(candidate.get("title"))
        if not cand_norm:
            continue
        if cand_norm == target_norm:
            # The same title on a different day is another task (a dentist visit
            # in December is not the open one from November).
            cand_date = _duplicate_date_prefix(candidate.get("start_at"))
            if not (target_date and cand_date and target_date != cand_date):
                likely.append(candidate)
            continue
        similarity = SequenceMatcher(None, target_norm, cand_norm).ratio()
        if similarity >= _DUPLICATE_SIMILARITY_THRESHOLD:
            cand_date = _duplicate_date_prefix(candidate.get("start_at"))
            if target_date == cand_date:
                likely.append(candidate)
    return likely


def _returned_to_chat(result, project_ids=()):
    """Record the Task rows a read tool returns, so a later ``get_task`` on one of them is not refused."""
    from ...services.turn_task_visibility import (
        note_tasks_seen, note_tasks_seen_in_turn, note_projects_seen_in_turn, task_ids_in,
    )

    try:
        note_tasks_seen(task_ids_in(result))
        note_tasks_seen_in_turn(task_ids_in(result))
        rows = [result] if isinstance(result, dict) and result.get("id") else result
        if isinstance(rows, list):
            project_ids = [*project_ids, *(row.get("project_id") for row in rows if isinstance(row, dict))]
        note_projects_seen_in_turn(project_ids)
    except Exception:  # noqa: BLE001 - recording must never fail the tool
        pass
    return result


def build_task_tools() -> list:
    """タスクのCRUD・割り当て・スケジュール関連ツールのツール群を生成して返す。"""

    @tool
    def list_tasks(
        project: str = "", project_id: str = "", status: str = "", search: str = "",
        include_closed: bool = False, limit: int = 100, offset: int = 0
    ) -> str:
        """List actionable project tasks; completed tasks are omitted by default.

        recurring_waiting contains recurring tasks waiting for their next occurrence,
        not unfinished work. waiting_next_occurrence means no current work is due.
        Tell the user that tasks with overdue=true are overdue.
        Use get_task with section=description to read the description.

        Use this before creating tasks so related work can reuse an existing
        parent instead of creating duplicate top-level containers. Prefer
        ``search_task_candidates`` for duplicate checks because it returns a
        bounded list; use ``get_task`` for one id.

        Args:
            project: Project UUID, slug, or name. Omit it to use the current project or Inbox.
            project_id: Explicit project UUID. Omit it to use the current project or Inbox.
            status: Optional task status filter.
            search: Optional task title/description search used to find related candidates.
            include_closed: Include completed tasks.
            limit: Maximum actionable tasks (1-200).
            offset: Number of actionable tasks to skip.
        """
        from ...memory.database import get_database_manager
        from ...services.task_management_service import TaskManagementService

        async def _list():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                )
                service = TaskManagementService()
                tasks = await service.list_tasks_for_chat(
                    session,
                    user_id=user_id,
                    project_id=resolved_project_id,
                    status=status or None,
                    search=search or None,
                    include_closed=include_closed, limit=limit, offset=offset,
                )
                # list_tasks_for_chat deliberately omits project IDs in its compact
                # projection. Resolve owners only for rows actually returned.
                from ...memory.models import Task
                from ...services.turn_task_visibility import task_ids_in
                from sqlalchemy import select

                returned_ids = []
                for task_id in task_ids_in(tasks):
                    try:
                        returned_ids.append(UUID(task_id))
                    except (ValueError, TypeError):
                        continue
                owners = []
                if returned_ids:
                    result = await session.execute(select(Task.project_id).where(Task.id.in_(returned_ids)))
                    owners = list(result.scalars().all())
                return tasks, owners
            finally:
                await session.close()

        tasks, owners = _run_async(_list())
        return _json(_returned_to_chat(tasks, owners))

    @tool
    def search_task_candidates(
        project: str = "",
        project_id: str = "",
        status: str = "",
        search: str = "",
        limit: int = 25,
    ) -> str:
        """Search lightweight task candidates before creating or updating tasks.

        Returns bounded id/title/status/project/parent/updated_at/snippet rows.
        Use ``get_task`` to inspect one candidate.

        Args:
            project: Project UUID, slug, or name. Omit it to use the current project or Inbox.
            project_id: Explicit project UUID. Omit it to use the current project or Inbox.
            status: Optional task status filter.
            search: Optional title/description search used to find related candidates.
            limit: Maximum candidates to return (1-50, default 25).
        """
        from ...memory.database import get_database_manager
        from ...services.task_management_service import TaskManagementService

        async def _search():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                )
                service = TaskManagementService()
                return await service.search_task_candidates(
                    session,
                    user_id=user_id,
                    project_id=resolved_project_id,
                    status=status or None,
                    search=search or None,
                    limit=limit,
                )
            finally:
                await session.close()

        return _json(_returned_to_chat(_run_async(_search())))

    @tool
    def get_task(
        task_id: str,
        project: str = "",
        project_id: str = "",
        section: str = "task",
        limit: int = 8,
        offset: int = 0,
        max_chars: int = 1500,
        fingerprint: str = "",
        item_id: str = "",
        search: str = "",
    ) -> str:
        """Read one Task's summary or a bounded page of a selected section.

        Larger page sizes are capped automatically. While has_more is true,
        repeat the same query with offset=next_offset and the returned
        fingerprint for text. On list pages has_more refers only to rows.
        For a truncated row, use its id as item_id without search to read
        the full text. For comments, continue from the excerpt length with
        fingerprint=content_fingerprint to avoid rereading the excerpt.

        Args:
            task_id: Task UUID.
            project: Optional project name, slug or UUID.
            project_id: Optional project UUID.
            section: task, description, metadata, comments, activities, references, occurrences, time_entries, or subtasks.
            limit: Positive row count per list page, capped at 20.
            offset: Use next_offset from the preceding page (row or character index).
            max_chars: Positive character count per field or page, capped at 8000.
            fingerprint: Required with nonzero text offset; copy it from the text page.
            item_id: UUID to page a comment, activity payload, reference metadata, or time entry's note and metadata.
            search: Optional substring in comments, activities, time entries, or subtask titles.
        """
        from ...memory.database import get_database_manager
        from ...services.task_management.read_projection import read_task_section
        from ...services.task_management_service import TaskManagementService

        if limit < 1 or max_chars < 1 or not 0 <= offset <= 2_147_483_647:
            hint = "Use positive limit and max_chars, and offset=0 or the returned next_offset."
            raise TaskToolInputError(hint, safe_code="invalid_page_bounds", safe_hint=hint)
        page_limit, page_chars = min(limit, 20), min(max_chars, 8000)
        if len(search) > 200:
            raise TaskToolInputError("Search must be at most 200 characters", safe_code="invalid_search")

        async def _get():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, _ = await _resolve_actor_and_project(
                    session, project=project, project_id=project_id,
                )
                return await read_task_section(
                    session,
                    service=TaskManagementService(),
                    user_id=user_id,
                    task_id=UUID(task_id),
                    section=section,
                    limit=page_limit,
                    offset=offset,
                    max_chars=page_chars,
                    fingerprint=fingerprint or None,
                    agent_view=True,
                    item_id=UUID(item_id) if item_id else None,
                    search=search.strip(),
                )
            finally:
                await session.close()

        payload = _run_async(_get())
        if section == "task":
            payload = _returned_to_chat(payload["task"])
        elif section == "subtasks":
            _returned_to_chat(payload["items"], (payload["project_id"],))
        if section != "task" and (page_limit != limit or page_chars != max_chars):
            payload["applied_bounds"] = {"limit": page_limit, "max_chars": page_chars}
        return json.dumps(localize_record_times(payload), ensure_ascii=False, separators=(",", ":"), default=str)

    @tool
    def create_task(
        title: str,
        description: str = "",
        project: str = "",
        project_id: str = "",
        parent_task_id: Optional[str] = None,
        due_date: str = "",
        start_at: str = "",
        end_at: str = "",
        all_day: bool = False,
        auto_close_on_due: bool = False,
        priority: str = "medium",
        assignee_ids: str = "",
        tag_ids: str = "",
        recurrence_rrule: str = "",
        recurrence_timezone: str = DEFAULT_TASK_TIMEZONE,
        tag_names: str = "",
        user_specified_fields: str = "",
        allow_duplicate: bool = False,
    ) -> str:
        """Create one task, optionally as a child of an existing task.

        Inspect the project's existing tasks first. Set `parent_task_id` only
        when the parent clearly contains this work; cross-cutting relationships
        are not parent/child containment. The service validates the parent and
        project invariant.

        The user's active learned Task rules (Memory rows titled
        「Task作成規則」) are applied automatically to Project, Due (end_at) and
        tags; the result's `task_rules.applied` and the Task's
        `metadata.applied_task_rules` show what was applied. Do not emulate a
        rule by hand. A rule yields only to what the user actually said in this
        request: pass `project` / `end_at` / tags only when the user stated them,
        never a guess (a Project the user did not name is ignored and the rule
        decides). If `task_rules.not_applied` reports a rule that could not be
        honoured (missing tag, moved Project), the Task is still created; tell
        the user.

        Args:
            title: Concise user-facing task title. Infer it from the concrete action/event. For reservation emails, use only venue/service + purpose such as "予約先 来店（サービス名）"; do not include appointment dates/times, parenthesized dates/times, generic labels like "予約確認タスク", or reservation numbers as the main title.
            description: Supporting details such as reservation number, date/time, price, coupon/point usage, contact information, cancellation notes, and the source email facts.
            project: UUID, slug, or project name. Omit it to use the current project or Inbox.
            project_id: Explicit project UUID. Omit it to use the current project or Inbox.
            parent_task_id: Existing parent task UUID when this is an actionable subtask. Omit it for an independent top-level deliverable.
            due_date: Date-only planned/due day in YYYY-MM-DD format when the task has a 予定日, deadline, or appointment day but no specific time. Use this instead of only mentioning the date in the response.
            start_at: Task start datetime when the content contains an appointment or scheduled work time.
            end_at: Task end datetime when known.
            all_day: True for date-only planned/due days.
            auto_close_on_due: Automatically close the task after its due time (opt-in; defaults to False).
            priority: Task priority; use medium when unspecified.
            assignee_ids: Comma-separated assignee user IDs.
            tag_ids: Comma-separated tag IDs.
            tag_names: Comma-separated existing tag names in the target project's Space. Missing or ambiguous names must be resolved with the user before creating the task; tags are not created automatically.
            recurrence_rrule: Recurrence rule when the task repeats.
            recurrence_timezone: Recurrence timezone.
            user_specified_fields: Comma-separated fields among project, end_at, tags that the user explicitly stated for this particular task in the current request. The server checks the claim against the user's own words and honours it only when it cannot read them. Leave empty otherwise.
            allow_duplicate: Set True only when creating a separate task despite similar existing tasks reported by a prior create_task duplicate check.
        """
        from ...memory.database import get_database_manager
        from ...services.project_context import get_runtime_project_context
        from ...services.task_management_service import TaskManagementService
        from ...services.task_rule_intent import TaskCallClaims
        from ...services.task_rule_learning import (
            apply_learned_task_rules,
            parse_user_specified_fields,
            tag_name_key,
        )
        from ...services.turn_context import get_turn_context

        # _run_asyncは別スレッドを使うため、境界を越える前に明示的に捕捉する。
        agent_run_id = get_current_agent_run_id()
        runtime_project = get_runtime_project_context() or {}
        turn_context = get_turn_context()
        explicit_project_ref = (project or project_id or "").strip()
        # 同じ実行（Agent Run / Job Attempt / チャットターン）で同じ内容の
        # create_task が繰り返されたら、新規作成せず先に作ったTaskを返す。
        idempotency_scope = idempotency.current_scope_key(agent_run_id)
        idempotency_digest = idempotency.fingerprint(
            title=title,
            description=description,
            project_ref=explicit_project_ref,
            parent_task_id=parent_task_id,
            due_date=due_date,
            start_at=start_at,
            end_at=end_at,
            all_day=all_day,
            auto_close_on_due=auto_close_on_due,
            priority=priority,
            assignee_ids=assignee_ids,
            tag_ids=tag_ids,
            tag_names=tag_names,
            recurrence_rrule=recurrence_rrule,
            recurrence_timezone=recurrence_timezone,
            user_specified_fields=user_specified_fields,
        )

        async def _existing_duplicate(session, service, user_id):
            if idempotency_scope is None:
                return None
            prior = idempotency.lookup(idempotency_scope, idempotency_digest)
            if prior is None:
                return None
            from ...memory.models import Task

            row = await session.get(Task, UUID(prior.task_id))
            if row is None or getattr(row, "deleted_at", None) is not None:
                # 作成後に削除されたなら、同じ内容でも新しく作ってよい。
                idempotency.forget(idempotency_scope, idempotency_digest)
                return None
            try:
                existing = dict(
                    await service.get_task(
                        session, user_id=user_id, task_id=UUID(prior.task_id)
                    )
                )
            except Exception:  # noqa: BLE001 - 取得できなければ作成時の結果を返す
                existing = dict(prior.result)
            existing["task_rules"] = prior.result.get("task_rules")
            existing["duplicate_create_suppressed"] = True
            existing["duplicate_create_note"] = (
                "同じ実行内で同じ内容の create_task が既に実行済みのため、"
                "新しい Task は作らず、先に作成した Task を返しました。"
            )
            return existing

        async def _create():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                )
                service = TaskManagementService()
                duplicate = await _existing_duplicate(session, service, user_id)
                if duplicate is not None:
                    return duplicate
                normalized_start_at, normalized_end_at, normalized_all_day = (
                    _normalize_task_schedule_inputs(
                        start_at=start_at,
                        end_at=end_at,
                        due_date=due_date,
                        all_day=all_day,
                    )
                )
                # Learned rules decide the final Project first, so tag names
                # resolve against the Space the Task is actually created in.
                requested_names = [name.strip() for name in tag_names.split(",") if name.strip()]
                rules = await apply_learned_task_rules(
                    session,
                    user_id=user_id,
                    title=title,
                    description=description,
                    resolved_project_id=resolved_project_id,
                    runtime_project_id=(
                        UUID(str(runtime_project["id"])) if runtime_project.get("id") else None
                    ),
                    start_at=normalized_start_at,
                    end_at=normalized_end_at,
                    all_day=normalized_all_day,
                    claims=TaskCallClaims(
                        project_refs=(explicit_project_ref,) if explicit_project_ref else (),
                        end_given=bool((end_at or "").strip()),
                        tag_names=tuple(requested_names),
                        tag_ids_given=bool((tag_ids or "").strip()),
                        declared=frozenset(parse_user_specified_fields(user_specified_fields)),
                    ),
                    turn=turn_context,
                    agent_run_id=agent_run_id,
                )
                resolved_project_id = rules.project_id
                normalized_end_at = rules.end_at
                parsed_parent_task_id = _parse_optional_uuid(parent_task_id)
                duplicate_checked = False
                if (
                    not allow_duplicate
                    and parsed_parent_task_id is None
                    and callable(getattr(service, "search_task_candidates", None))
                ):
                    candidates = await service.search_task_candidates(
                        session,
                        user_id=user_id,
                        project_id=resolved_project_id,
                        search=title,
                        limit=10,
                    )
                    duplicate_checked = True
                    likely_duplicates = _find_likely_duplicate_tasks(
                        candidates,
                        title=title,
                        start_at=normalized_start_at,
                        end_at=normalized_end_at,
                    )
                    if likely_duplicates:
                        shown_candidates = likely_duplicates[:5]
                        _returned_to_chat(
                            shown_candidates,
                            [resolved_project_id] if resolved_project_id else (),
                        )
                        return {
                            "created": False,
                            "status": "duplicate_candidates_found",
                            "system_failure": False,
                            "outcome": "needs_user",
                            "candidates": shown_candidates,
                            "message": (
                                "類似する既存タスクが見つかりました。同一タスクなら更新し、"
                                "別タスクとして作成する場合は allow_duplicate=true で create_task を再実行してください。"
                            ),
                        }
                resolved_tag_ids = _parse_ids(tag_ids)
                if requested_names or rules.removed_tag_names:
                    if resolved_project_id is None:
                        raise TaskToolInputError(
                            "Select a project with a Space before using tag names",
                            safe_code="task_space_required",
                            safe_hint="タグ名を指定するには Space に属するプロジェクトを選択してください。",
                        )
                    available_tags = await service.list_tags(
                        session, user_id=user_id, project_id=resolved_project_id
                    )
                    for name in requested_names:
                        matches = [tag for tag in available_tags if tag["name"] == name]
                        if len(matches) != 1:
                            raise TaskToolInputError(
                                f"Tag not found or ambiguous in project Space: {name}. "
                                "Ask the user to resolve the tag before creating the task.",
                                safe_code="task_tag_not_found",
                                safe_hint="指定されたタグ名がプロジェクトの Space に見つからないか、複数に一致しました。",
                            )
                        tag_id = UUID(str(matches[0]["id"]))
                        if tag_id not in resolved_tag_ids:
                            resolved_tag_ids.append(tag_id)
                    removed = {
                        UUID(str(tag["id"]))
                        for tag in available_tags
                        if tag_name_key(tag["name"]) in rules.removed_tag_names
                    }
                    resolved_tag_ids = [t for t in resolved_tag_ids if t not in removed]
                for tag_id in rules.add_tag_ids:
                    if tag_id not in resolved_tag_ids:
                        resolved_tag_ids.append(tag_id)
                task_kwargs = {
                    "user_id": user_id,
                    "project_id": resolved_project_id,
                    "parent_task_id": parsed_parent_task_id,
                    "title": title,
                    "description": description or None,
                    "priority": priority or "medium",
                    "start_at": normalized_start_at,
                    "end_at": normalized_end_at,
                    "all_day": normalized_all_day,
                    "auto_close_on_due": auto_close_on_due,
                    "assignee_ids": _parse_ids(assignee_ids),
                    "tag_ids": resolved_tag_ids,
                    "recurrence_rrule": recurrence_rrule or None,
                    "recurrence_timezone": recurrence_timezone
                    or DEFAULT_TASK_TIMEZONE,
                    "agent_run_id": agent_run_id,
                    "commit": False,
                }
                rule_metadata: dict = {}
                if rules.applied:
                    rule_metadata["applied_task_rules"] = rules.applied
                if rules.diagnostics:
                    rule_metadata["task_rules_not_applied"] = rules.diagnostics
                if rule_metadata:
                    rule_metadata["task_rule_user_fields"] = rules.user_fields
                    task_kwargs["task_metadata"] = rule_metadata
                task = await service.create_task(session, **task_kwargs)
                if duplicate_checked:
                    task["duplicate_check"] = {"checked": True, "matched": 0}
                rules.mark_used()
                task["task_rules"] = {
                    "applied": rules.applied,
                    "not_applied": rules.not_applied,
                }
                if agent_run_id:
                    from sqlalchemy import select
                    from ...memory.models import AgentRun, TaskAppLink

                    run = await session.get(AgentRun, UUID(str(agent_run_id)))
                    if run is not None and run.app_id is not None:
                        normalized_text = f"{title} {description}".casefold()
                        if any(marker in normalized_text for marker in ("fix", "bug", "修正", "不具合", "障害")):
                            relation_type = "fixes"
                        elif any(marker in normalized_text for marker in ("test", "検証", "テスト", "確認")):
                            relation_type = "tests"
                        elif any(marker in normalized_text for marker in ("release", "リリース", "公開", "配布")):
                            relation_type = "releases"
                        elif any(marker in normalized_text for marker in ("use", "利用", "運用", "実行")):
                            relation_type = "uses"
                        elif any(marker in normalized_text for marker in ("related", "関連", "参照", "連携")):
                            relation_type = "related"
                        else:
                            relation_type = "develops"
                        link_query = select(TaskAppLink).where(
                            TaskAppLink.task_id == UUID(str(task["id"])),
                            TaskAppLink.app_id == run.app_id,
                            TaskAppLink.relation_type == relation_type,
                        )
                        link_query = link_query.where(
                            TaskAppLink.target_id.is_(None)
                            if run.app_target_id is None
                            else TaskAppLink.target_id == run.app_target_id
                        )
                        if await session.scalar(link_query) is None:
                            session.add(TaskAppLink(
                                task_id=UUID(str(task["id"])),
                                app_id=run.app_id,
                                target_id=run.app_target_id,
                                relation_type=relation_type,
                                created_by=user_id,
                            ))
                        task["app_id"] = str(run.app_id)
                        task["app_target_id"] = str(run.app_target_id) if run.app_target_id else None
                        task["app_relation_type"] = relation_type
                from ...services.task_management.tasks import _assert_generation_mutation_allowed

                _assert_generation_mutation_allowed()
                await session.commit()
                if idempotency_scope is not None:
                    idempotency.record(
                        idempotency_scope,
                        idempotency_digest,
                        task_id=str(task["id"]),
                        result=task,
                    )
                await service._broadcast("task_created", task)
                return task
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

        if idempotency_scope is None:
            return _json(_run_async(_create()))
        # 並列ツール呼び出しが同時に来ても、先の作成が済むまで後の呼び出しを待たせる。
        with idempotency.scope_guard(idempotency_scope):
            return _json(_run_async(_create()))

    @tool
    def update_task(
        task_id: str,
        title: str = "",
        description: str = "",
        status: str = "",
        priority: str = "",
        project: str = "",
        project_id: str = "",
        parent_task_id: Optional[str] = _PARENT_TASK_ID_UNSET,
        due_date: str = "",
        start_at: str = "",
        end_at: str = "",
        all_day: Optional[bool] = None,
        auto_close_on_due: Optional[bool] = None,
        assignee_ids: str = "",
        recurrence_rrule: str = "",
        recurrence_timezone: str = "",
        close_incomplete_subtasks: bool = False,
    ) -> str:
        """Update task details, including its hierarchy placement.

        `due_date` is for date-only 予定日/deadlines. A date alone preserves
        existing times and duration; include times to change them. Set all_day
        only when the user explicitly asks for an all-day task. Closing a task with
        incomplete direct subtasks requires `close_incomplete_subtasks=True`;
        this explicit flag closes those subtasks in the same transaction.
        `auto_close_on_due` enables/disables due-date auto completion; omit it
        to leave the existing setting unchanged. Omit `parent_task_id` to keep
        the current parent, pass a parent UUID to reparent, or pass an empty string
        to make the task top-level. The service validates cycles and project
        membership.
        Setting `status="cancelled"` marks the task as 取り消し (cancelled),
        NOT deletion. If the user asked to 削除 (delete) a task and no deletion
        tool is available, do not tell the user it was deleted; explicitly state
        that it was set to 取り消し (cancelled) and remains in the task 一覧.

        Args:
            parent_task_id: Omit to preserve the current parent; UUID to reparent; empty string to detach to top level.
        """
        from ...memory.database import get_database_manager
        from ...services.task_management_service import TaskManagementService

        async def _update():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                )
                service = TaskManagementService()
                updates = {}
                if title:
                    updates["title"] = title
                if description:
                    updates["description"] = description
                if status:
                    updates["status"] = status
                if priority:
                    updates["priority"] = priority
                if project or project_id:
                    updates["project_id"] = resolved_project_id
                if parent_task_id is not _PARENT_TASK_ID_UNSET:
                    updates["parent_task_id"] = (
                        UUID(parent_task_id) if parent_task_id else None
                    )
                if due_date or start_at or end_at:
                    normalized_start_at, normalized_end_at, normalized_all_day = (
                        _normalize_task_schedule_inputs(
                            start_at=start_at,
                            end_at=end_at,
                            due_date=due_date,
                            all_day=all_day,
                        )
                    )
                    date_value = (due_date or start_at or end_at or "").strip()
                    if (all_day is None and sum(bool(x) for x in (due_date, start_at, end_at)) == 1
                            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_value)):
                        updates["_date_only_shift_to"] = normalized_start_at or normalized_end_at
                        updates["_date_only_shift_anchor"] = "end" if due_date or end_at else "start"
                    if normalized_start_at is not None:
                        updates["start_at"] = normalized_start_at
                    if normalized_end_at is not None:
                        updates["end_at"] = normalized_end_at
                    updates["all_day"] = normalized_all_day
                if auto_close_on_due is not None:
                    updates["auto_close_on_due"] = auto_close_on_due
                if assignee_ids:
                    updates["assignee_ids"] = _parse_ids(assignee_ids)
                if recurrence_rrule:
                    updates["recurrence_rrule"] = recurrence_rrule
                if recurrence_timezone:
                    updates["recurrence_timezone"] = recurrence_timezone
                task = await service.update_task(
                    session,
                    user_id=user_id,
                    task_id=UUID(task_id),
                    updates=updates,
                    close_incomplete_subtasks=close_incomplete_subtasks,
                )
                return task
            finally:
                await session.close()

        return _json(_run_async(_update()))

    @tool
    def delete_task(task_id: str) -> str:
        """Soft-delete a task by id."""
        from ...memory.database import get_database_manager
        from ...memory.models import Task
        from ...services.task_management_service import TaskManagementService

        async def _delete():
            db = get_database_manager()
            session = await db.get_session()
            try:
                parsed_task_id = UUID(task_id)
                task = await session.get(Task, parsed_task_id)
                if task is None or task.deleted_at is not None:
                    raise ValueError("Task not found.")
                task_title = task.title
                task_start_at = task.start_at
                task_end_at = task.end_at
                task_all_day = task.all_day
                user_id, _ = await _resolve_actor_and_project(
                    session,
                    project_id=str(task.project_id),
                )
                await TaskManagementService().delete_task(
                    session,
                    user_id=user_id,
                    task_id=parsed_task_id,
                )
                return {
                    "success": True,
                    "task_id": str(parsed_task_id),
                    "title": task_title,
                    "start_at": task_start_at,
                    "end_at": task_end_at,
                    "all_day": task_all_day,
                }
            finally:
                await session.close()

        try:
            return _json(_run_async(_delete()))
        except Exception as exc:
            return _json({"success": False, "error": str(exc)})

    @tool
    def assign_task(
        task_id: str, assignee_ids: str, project: str = "", project_id: str = ""
    ) -> str:
        """Replace task assignees. `project` accepts a UUID, slug, or project name."""
        from ...memory.database import get_database_manager
        from ...services.task_management_service import TaskManagementService

        async def _assign():
            db = get_database_manager()
            session = await db.get_session()
            try:
                user_id, resolved_project_id = await _resolve_actor_and_project(
                    session,
                    project=project,
                    project_id=project_id,
                )
                updates = {"assignee_ids": _parse_ids(assignee_ids)}
                if project or project_id:
                    updates["project_id"] = resolved_project_id
                service = TaskManagementService()
                return await service.update_task(
                    session,
                    user_id=user_id,
                    task_id=UUID(task_id),
                    updates=updates,
                )
            finally:
                await session.close()

        return _json(_run_async(_assign()))

    @tool
    def schedule_task(
        task_id: str,
        due_date: str = "",
        start_at: str = "",
        end_at: str = "",
        all_day: Optional[bool] = None,
        auto_close_on_due: Optional[bool] = None,
        recurrence_rrule: str = "",
        recurrence_timezone: str = "",
    ) -> str:
        """Update task scheduling fields and recurrence.

        A date alone preserves existing times and duration; include times to change
        them. Set all_day only when the user explicitly requests an all-day task.
        Use due_date for date-only deadlines.
        """
        from ...memory.database import get_database_manager
        from ...memory.models import Task
        from ...services.task_management_service import TaskManagementService

        async def _schedule():
            db = get_database_manager()
            session = await db.get_session()
            try:
                parsed_task_id = UUID(task_id)
                task = await session.get(Task, parsed_task_id)
                if task is None or task.deleted_at is not None:
                    raise ValueError("Task not found.")
                user_id, _ = await _resolve_actor_and_project(
                    session,
                    project_id=str(task.project_id),
                )
                updates = {}
                if due_date or start_at or end_at:
                    normalized_start_at, normalized_end_at, normalized_all_day = (
                        _normalize_task_schedule_inputs(
                            start_at=start_at,
                            end_at=end_at,
                            due_date=due_date,
                            all_day=all_day,
                        )
                    )
                    date_value = (due_date or start_at or end_at or "").strip()
                    if (all_day is None and sum(bool(x) for x in (due_date, start_at, end_at)) == 1
                            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_value)):
                        updates["_date_only_shift_to"] = normalized_start_at or normalized_end_at
                        updates["_date_only_shift_anchor"] = "end" if due_date or end_at else "start"
                    if normalized_start_at is not None:
                        updates["start_at"] = normalized_start_at
                    if normalized_end_at is not None:
                        updates["end_at"] = normalized_end_at
                    updates["all_day"] = normalized_all_day
                if auto_close_on_due is not None:
                    updates["auto_close_on_due"] = auto_close_on_due
                if recurrence_rrule:
                    updates["recurrence_rrule"] = recurrence_rrule
                if recurrence_timezone:
                    updates["recurrence_timezone"] = recurrence_timezone
                service = TaskManagementService()
                return await service.update_task(
                    session,
                    user_id=user_id,
                    task_id=parsed_task_id,
                    updates=updates,
                )
            finally:
                await session.close()

        return _json(_run_async(_schedule()))

    return [
        list_tasks,
        search_task_candidates,
        get_task,
        create_task,
        update_task,
        delete_task,
        assign_task,
        schedule_task,
    ]
