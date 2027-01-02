"""Save one explicitly selected current-chat image to an authorized Contact."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from starlette.concurrency import run_in_threadpool

from .core import ToolDefinition, ToolParam
from ..llm.generation_cancellation import raise_if_generation_mutation_blocked
from ..memory.database import get_database_manager
from ..services.chat_search_sources import saved_attachment_sources
from ..services.personal_finance_attachment_source import _read_bounded
from ..services.search_sources import SearchScope, SearchSourceResolver, SourceUnavailable
from ..services.turn_context import get_turn_context, is_owner_chat_turn
from .os_operations.tools import _get_user_files_root


async def _save_contact_image(node_id: str, attachment_index: int, shared_at: str = "",
                              source_url: str = "", message: str = "", note: str = "",
                              preserve_original: bool = False):
    """Only the current authenticated user's current user message can supply bytes."""
    turn = get_turn_context()
    if (not turn.user_id or not turn.session_id or not turn.message_id
            or not is_owner_chat_turn(turn) or turn.project_id or turn.task_id):
        raise PermissionError("personal chat context required")
    try:
        actor, session_id, message_id, contact_id = map(UUID, (str(turn.user_id), str(turn.session_id),
                                                                  str(turn.message_id), str(node_id)))
        timestamp = datetime.fromisoformat(shared_at.replace("Z", "+00:00")) if shared_at else None
    except (ValueError, TypeError, AttributeError):
        raise ValueError("invalid identifier or shared_at") from None
    if type(attachment_index) is not int or attachment_index < 0:
        raise ValueError("invalid attachment index")
    if timestamp is not None and timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
    raise_if_generation_mutation_blocked()
    session = await get_database_manager().get_session()
    try:
        root = _get_user_files_root()
        resolver = SearchSourceResolver(session, SearchScope(actor, project_scope_restricted=True), workspace_root=root)

        async def check_context():
            if get_turn_context() is not turn:
                raise PermissionError("chat context changed")
            raise_if_generation_mutation_blocked()
            conversation = await resolver._conversation(session_id)
            if (str(conversation.user_id) != str(actor) or conversation.project_id is not None
                    or conversation.is_group_chat or conversation.app_id or conversation.app_target_id
                    or conversation.parent_session_id or conversation.is_active is False):
                raise PermissionError("owner private chat required")
            if get_turn_context() is not turn:
                raise PermissionError("chat context changed")
            raise_if_generation_mutation_blocked()

        await check_context()
        selected = await saved_attachment_sources(resolver, session_id=session_id, message_id=message_id,
                                                  indices=[attachment_index])
        if len(selected) != 1 or selected[0]["kind"] != "image":
            raise ValueError("selected attachment is not an image")
        source = await resolver.resolve(selected[0]["ref"])
        if source.path is None:
            raise SourceUnavailable()
        content, digest = await run_in_threadpool(_read_bounded, source.path)
        await check_context()
        # Re-resolve the DB reference after reading; never accept a caller path or URL.
        await saved_attachment_sources(resolver, session_id=session_id, message_id=message_id,
                                       indices=[attachment_index])
        fresh = await resolver.resolve(selected[0]["ref"])
        if fresh.path is None:
            raise SourceUnavailable()
        _, fresh_digest = await run_in_threadpool(_read_bounded, fresh.path)
        if digest != fresh_digest:
            raise SourceUnavailable(reason="source_changed")
        await check_context()
        from ..services.contact_media import save_contact_media
        return await save_contact_media(session, root, contact_id, actor, content,
                                        shared_at=timestamp, source_url=source_url or None,
                                        message=message or None, note=note or None,
                                        preserve_original=preserve_original, source_conversation_id=session_id,
                                        source_message_id=message_id, source_attachment_index=attachment_index)
    finally:
        await session.close()


def build_contact_media_tools() -> list[ToolDefinition]:
    return [ToolDefinition(
        name="docs_save_contact_image",
        description=("Save an explicitly requested image attached to the current user message to one Contact. "
                     "Use docs_search to identify the exact Contact UUID; ask if ambiguous. "
                     "Select the explicit attachment index. Only provide source URL, sharing time, quoted original "
                     "message or user comment when explicitly supplied; never infer them from the upload."),
        function=_save_contact_image,
        parameters=[
            ToolParam("node_id", "string", "UUID of the uniquely identified Contact"),
            ToolParam("attachment_index", "integer", "Zero-based index of the explicitly selected current attachment"),
            ToolParam("shared_at", "string", "Explicit original sharing time in ISO 8601", required=False, default=""),
            ToolParam("source_url", "string", "Explicit original source URL (metadata only)", required=False, default=""),
            ToolParam("message", "string", "Explicit original message or quotation", required=False, default=""),
            ToolParam("note", "string", "User's separate comment", required=False, default=""),
            ToolParam("preserve_original", "boolean", "Preserve original only when explicitly requested", required=False, default=False),
        ], is_async=True, owner="docs", side_effect="mutation", risk="medium", supports_parallel=False,
    )]
