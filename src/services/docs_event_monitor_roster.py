"""Personal Docs bridge to the local EventMonitor roster."""
from __future__ import annotations

import os
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..features import Features
from ..memory.models import DocsLibrary, KnowledgeNode
from .docs_acl import can_read_node, library_can_read, library_can_write
from .docs_graph_service import DocsGraphService
from .event_monitor_roster import EventMonitorRosterError, request_event_monitor_roster

_ACTIONS = {"status", "search", "get_account", "get_identity", "unresolved", "operation_status", "upsert_note", "rename_identity", "link_account", "unlink_account", "reject_relation", "adopt_csv_name"}
_WRITES = {"upsert_note", "rename_identity", "link_account", "unlink_account", "reject_relation", "adopt_csv_name", "ensure_reference"}
_PREFIX = "event_monitor_roster:"


def _fail(code: str, status: int, message: str):
    raise EventMonitorRosterError(code, message, status)


def _uuid(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        _fail("invalid_request", 400, "UUID が不正です。")


async def run_docs_event_monitor_roster(session, actor_id: UUID, action: str, args: dict, *, docs_library_id: UUID | None = None, instance_id: str | None = None):
    if Features.is_enterprise():
        _fail("disabled", 403, "名簿連携は無効です。")
    try:
        owner = UUID(os.environ.get("AOITALK_EVENT_MONITOR_ROSTER_OWNER_USER_ID", ""))
    except (ValueError, TypeError):
        _fail("disabled", 503, "名簿連携の所有者が設定されていません。")
    if actor_id != owner:
        _fail("forbidden", 403, "名簿連携へのアクセス権限がありません。")
    if not isinstance(args, dict) or action not in _ACTIONS | {"ensure_reference", "get_reference"}:
        _fail("invalid_request", 400, "名簿リクエストが不正です。")
    if action != "status":
        if instance_id is None:
            _fail("invalid_request", 400, "インスタンス ID が必要です。")
        instance_id = str(_uuid(instance_id))
    elif instance_id is not None:
        instance_id = str(_uuid(instance_id))

    result = await session.execute(select(DocsLibrary).where(DocsLibrary.owner_user_id == owner, DocsLibrary.library_type == "personal"))
    library = result.scalar_one_or_none()
    if library is None or (docs_library_id is not None and library.id != docs_library_id):
        _fail("forbidden", 403, "Personal Docs ライブラリが必要です。")
    if not await library_can_read(session, library, actor_id) or (action in _WRITES and not await library_can_write(session, library, actor_id)):
        _fail("forbidden", 403, "Docs ライブラリへの権限がありません。")

    if action == "get_reference":
        if set(args) != {"node_id"}:
            _fail("invalid_request", 400, "参照が不正です。")
        node = await session.get(KnowledgeNode, _uuid(args["node_id"]))
        prefix = f"{_PREFIX}{instance_id}:account:"
        key = str(getattr(node, "system_key", "") or "")
        if (node is None or node.docs_library_id != library.id or node.project_id is not None or node.parent_id is not None or not key.startswith(prefix) or not await can_read_node(session, node, actor_id, library=library)):
            _fail("not_found", 404, "参照が見つかりません。")
        account_id = _uuid(key[len(prefix):])
        if key != f"{prefix}{account_id}":
            _fail("not_found", 404, "参照が見つかりません。")
        return {"node_id": str(node.id), "account_id": str(account_id), "instance_id": instance_id}

    if action == "ensure_reference":
        if set(args) != {"account_id"}:
            _fail("invalid_request", 400, "参照が不正です。")
        account_id = _uuid(args["account_id"])
        await request_event_monitor_roster("get_account", {"account_id": str(account_id)}, expected_instance_id=instance_id)
        key = f"{_PREFIX}{instance_id}:account:{account_id}"
        async def find():
            result = await session.execute(select(KnowledgeNode).where(KnowledgeNode.docs_library_id == library.id, KnowledgeNode.system_key == key))
            return result.scalar_one_or_none()
        node = await find()
        if node is None:
            try:
                async with session.begin_nested():
                    node = await DocsGraphService(session).create_node(docs_library_id=library.id, user_id=actor_id, title="EventMonitor アカウント参照", system_key=key)
            except IntegrityError:
                node = await find()
                if node is None:
                    raise
        if node.project_id is not None or node.parent_id is not None or not await can_read_node(session, node, actor_id, library=library, required="write"):
            _fail("conflict", 409, "参照の所属が不正です。")
        return {"node_id": str(node.id), "account_id": str(account_id), "instance_id": instance_id}
    return await request_event_monitor_roster(action, args, expected_instance_id=instance_id)
