"""What AoiDots itself can do besides the kanban: make an image or a video, and prefer a model for a while."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
import uuid

MEDIA = "media"  # The source of a card that makes an image or a video.
_MEDIA_KEYS = ("kind", "prompt", "negative_prompt", "workflow_name", "width", "height", "frames", "fps", "seed", "nsfw")


HOST_TOOLS = (
    "docs_search", "docs_read", "docs_create_nodes", "docs_mutate", "docs_delete_node",
    "search_past_chats", "read_chat_session",  # Conversations and memories from before the runtime.
    "propose_work_rule", "list_work_rules", "undo_last_work_rule",
    "list_tasks", "get_task", "create_task", "update_task", "list_calendar",
    "web_search", "web_fetch", "x_search", "browser_agent",
    # edition:personal begin personal-ai
    "media_assistant", "docs_ledger_record", "docs_ledger_query",
    "personal_health_overview", "personal_health_summary", "personal_health_record",
    "personal_intake_search",
    # edition:personal end personal-ai
)


def own_tools(host: Any) -> list[Any]:
    from src.jobs import model_ledger, model_priority

    from .chats.desk_tool import chats_tool

    tools = [chats_tool(host)]
    # edition:personal begin media
    tools.append(_media_tool(host))
    # edition:personal end media
    from src.tools.core import ToolDefinition, ToolParam

    async def prefer(action: str, rules: list[dict[str, Any]] | None = None, rule_id: str = "", clear_all: bool = False) -> Any:
        from . import aoidots_kanban
        from src.jobs import quota_status

        statuses, owner = quota_status.cached(), str(host.owner)
        async with aoidots_kanban.get_kanban().session() as db:
            if action == "list":
                rows = await asyncio.to_thread(model_ledger.ledger, host.config)
                return {"rules": [model_priority.serialize_rule(rule, statuses)
                                  for rule in await model_priority.list_active_rules(db, owner, statuses=statuses)],
                        "quota_resets": {key: status.resets_at.isoformat() for key, status in statuses.items() if status.resets_at},
                        "ledger_ids": [{"id": row.id, "label": row.label, "executor": row.executor} for row in rows if row.enabled]}
            if action == "set":
                if not rules:
                    raise ValueError("rules が必要です")
                changed = await model_priority.set_rules(db, owner, rules, statuses=statuses, config=host.config)
            elif action == "clear":
                if not (rule_id or clear_all):
                    raise ValueError("rule_id か clear_all が必要です")
                changed = await model_priority.clear_rules(db, owner, rule_id=rule_id or None, clear_all=clear_all)
            else:
                raise ValueError("action must be list, set or clear")
            await db.commit()
            return {"action": action, "rules": [model_priority.serialize_rule(rule, statuses) for rule in changed]}

    rule = {"type": "object", "required": ["ledger_id", "use"], "properties": {
        "ledger_id": {"type": "string"}, "use": {"type": "string", "enum": list(model_priority.PRIORITY_USES)},
        "direction": {"type": "string", "enum": ["prefer", "avoid"]}, "rank": {"type": "integer", "minimum": 1},
        "effort": {"type": "string"}, "expires_at": {"type": "string"}, "until_reset": {"type": "boolean"},
        "reason": {"type": "string"}, "replace_rule_id": {"type": "string"}, "order_only": {"type": "boolean"}}}
    tools.append(ToolDefinition(
        name="model_priority", function=prefer, is_async=True, side_effect="writes", owner="aoidots",
        description="本人が頼んだ時だけ、仕事に使うモデルの一時的な優先・回避を管理する。listで経路のIDと今の指定を確かめ、"
                    "用途ごとに期限(expires_at、または次の回復まで=until_reset)を付ける。期限が分からなければ登録しない。",
        parameters=[
            ToolParam("action", "string", "list=今の指定とIDを見る、set=登録、clear=解除", enum=["list", "set", "clear"]),
            ToolParam("rules", "array", "setで登録する指定", required=False, schema={"type": "array", "items": rule}),
            ToolParam("rule_id", "string", "clearで消す指定のID", required=False, default=""),
            ToolParam("clear_all", "boolean", "clearで全部消す時だけtrue", required=False, default=False),
        ]))
    return tools


# edition:personal begin media
def _media_tool(host: Any) -> Any:
    from src.tools.core import ToolDefinition, ToolParam

    async def make(title: str = "", **request: Any) -> Any:
        from .turn_context import get_turn_context
        from .agent_media_generation_job import request_from_options
        from .aoidots_kanban import get_kanban, view

        wanted = {key: request[key] for key in _MEDIA_KEYS if request.get(key) not in (None, "")}
        checked = request_from_options(wanted)
        turn = get_turn_context()
        conversation = turn.session_id
        return view(await get_kanban().add(
            host.owner, title.strip() or ("画像" if checked.kind == "image" else "動画") + "の生成", checked.prompt,
            key=f"media:{conversation}:{turn.message_id}:{turn.tool_call_id or uuid.uuid4().hex}", source=MEDIA, conversation_id=conversation,
            options={"media": wanted, **({} if conversation else {"quiet": True})}))

    return ToolDefinition(
        name="generate_media", function=make, is_async=True, side_effect="writes", owner="aoidots",
        description="画像か短い動画を無料の経路で作る。裏で進み、できたファイルは会話へ自動で届く。"
                    "同じ依頼を二重に出さない。",
        parameters=[
            ToolParam("kind", "string", "image か video", enum=["image", "video"]),
            ToolParam("prompt", "string", "英語で、被写体・構図・画風・色調"),
            ToolParam("title", "string", "短い件名", required=False, default=""),
            ToolParam("negative_prompt", "string", "英語で、避けるもの", required=False, default=""),
            ToolParam("workflow_name", "string", "本人がComfyUIのワークフローを指定した時だけ", required=False, default=""),
            *(ToolParam(name, kind, required=False) for name, kind in (
                ("width", "integer"), ("height", "integer"), ("frames", "integer"), ("fps", "number"), ("seed", "integer"))),
            ToolParam("nsfw", "boolean", "成人向けの依頼だけtrue", required=False, default=False),
        ])


async def run_media(kanban: Any, card: Any) -> dict[str, Any]:
    """Make what the card asks for and keep it where the conversation can show it."""
    from src.jobs.types import RouteEntry

    from .agent_media_generation_job import EXECUTOR_ID
    from .aoidots_external import attempt

    route = RouteEntry(EXECUTOR_ID, "comfyui", card.options["media"]["kind"], options=card.options["media"])
    result, _ = await attempt(kanban, card, route, card.body)
    if not result.succeeded:
        detail = (result.output_json or {}).get("detail")
        return {"status": "failed", "error": "\n".join(filter(None, [result.output_text or "生成に失敗しました", detail or result.error_message]))}
    files = [await _keep(kanban, card, artifact) for artifact in result.artifacts]
    shown = "\n".join(file["show"] for file in files)
    return {"status": "done", "result": {"files": files},
            "summary": f"{result.output_text}\n\n{shown}"}


async def _keep(kanban: Any, card: Any, artifact: Any) -> dict[str, Any]:
    from src.memory.models import GeneratedMedia

    from . import generated_media_service as media
    from .media_index_worker import notify_media_source

    source, mime = Path(artifact.path), artifact.metadata["mime_type"]
    ident, data = uuid.uuid4(), await asyncio.to_thread(source.read_bytes)
    relative = media._relative_path(ident.hex, source.suffix)
    await media.write_media(relative, data, media.STORAGE_ROOT)
    async with kanban.session() as db:
        db.add(GeneratedMedia(
            id=ident, owner_user_id=str(card.owner_id), context_type="conversation" if card.conversation_id else "card",
            context_id=str(card.conversation_id or card.id), storage_key=ident.hex, mime_type=mime, byte_size=len(data),
            relative_path=relative, status="succeeded", prompt_meta={**card.options["media"], "card_id": str(card.id)}))
        await db.commit()
    await asyncio.to_thread(source.unlink, True)
    notify_media_source(str(card.owner_id), "generated_media", ident)
    show = (media.generated_image_tag(str(ident)) if mime.startswith("image/")
            else f"[動画を開く]({media.media_public_url(str(ident))})")
    return {"id": str(ident), "mime_type": mime, "path": str(media._absolute_path(relative).resolve()), "show": show}
# edition:personal end media
