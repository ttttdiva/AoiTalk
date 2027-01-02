"""Owner-scoped automation management from ordinary authenticated Chat."""
from __future__ import annotations

from typing import Any
import json

from .core import tool
from .operations_direct import _turn_actor
from src.memory.database import get_database_manager
from src.services.turn_context import get_turn_context
from src.services.automation_platform.service import AutomationService


def _service(*, write=False):
    turn = get_turn_context()
    actor = _turn_actor()
    # A periodic model, child Job, or tool-returned page cannot create new
    # recurring authority; the request must belong to an interactive turn.
    if write and (turn.job_id or turn.suppress_automatic_context or not turn.human_turn):
        raise PermissionError("interactive automation request required")
    return AutomationService(get_database_manager()), actor["id"]


@tool
async def automation_create(name: str, goal: str, trigger: dict[str, Any],
                            execution_mode: str = "direct",
                            steps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """利用者の依頼で自動化を登録する。定型のAI生成はdirect。固定工程はkind=ai, instructionまたはkind=procedure, procedure=registered_script（parameters.script_id、input）、jev_browser（parameters.goal、start_url、completion_textまたはcompletion_url）、jev_decision（parameters.questions、input。choice/score/noulの全選択肢に意味・境界・反例を説明し、不明を明示）。登録済みスクリプトIDのみ。複雑な仕事はjob。triggerはkind=schedule, mode=once/interval/daily/weekly/monthly/cronと必要日時。"""
    service, owner = _service(write=True)
    turn = get_turn_context()
    request_id = f"chat:{turn.session_id}:{turn.message_id}:{turn.tool_call_id}" if turn.message_id and turn.tool_call_id else None
    return await service.create(owner, {"name": name, "goal": goal, "trigger": trigger,
        "execution_mode": execution_mode, "steps": steps or [],
        "project_id": turn.project_id}, request_id=request_id)


@tool
async def automation_list() -> list[dict[str, Any]]:
    """現在の利用者の自動化の一覧を取得する。"""
    service, owner = _service()
    return await service.list(owner)


@tool
async def automation_history(automation_id: str) -> list[dict[str, Any]]:
    """指定した自動化の実行履歴と結果を取得する。"""
    service, owner = _service()
    return await service.history(owner, automation_id)


@tool
async def automation_update(automation_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    """利用者が指定した自動化の名前、指示、実行条件、方式、固定工程などを変更する。先に一覧でIDを確認する。"""
    from src.services.automation_platform.schemas import AutomationInput
    service, owner = _service(write=True)
    row = await service.get(owner, automation_id)
    if set(changes) - set(AutomationInput.model_fields):
        raise ValueError("automation fields invalid")
    current = {key: row[key] for key in AutomationInput.model_fields if key in row}
    return await service.replace(owner, automation_id, {**current, **changes})


@tool
async def automation_control(automation_id: str, action: str) -> dict[str, Any]:
    """利用者の依頼で自動化を pause / resume / run / delete する。"""
    service, owner = _service(write=True)
    if action in {"pause", "resume"}:
        return await service.set_enabled(owner, automation_id, action == "resume")
    if action == "run":
        turn = get_turn_context()
        key = f"chat:{turn.message_id}:{turn.tool_call_id}" if turn.message_id and turn.tool_call_id else None
        return await service.run_now(owner, automation_id, request_id=key)
    if action == "delete":
        await service.delete(owner, automation_id)
        return {"deleted": True}
    raise ValueError("invalid automation action")


@tool
async def automation_procedures() -> dict[str, Any]:
    """直接実行に登録済みのスクリプトIDと手続き名を取得する。"""
    from src.services.automation_platform.direct import SCRIPT_ROOT
    _service()
    try:
        scripts = sorted(json.loads((SCRIPT_ROOT / "manifest.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        scripts = []
    return {"procedures": ["registered_script", "jev_browser", "jev_decision"], "registered_scripts": scripts}


AUTOMATION_TOOL_DEFINITIONS = (automation_create, automation_list, automation_history, automation_update, automation_control, automation_procedures)
