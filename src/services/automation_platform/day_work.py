"""One generation for all the notes arising from one piece of work."""
from __future__ import annotations

import json

from src.jobs import librarian, secretary
from src.llm.text_records import read_records
from src.services import aoidots_skills as skills

from . import direct


async def tidy(board, owner, entry_id, *, card=None, reading=None):
    task = None
    local = False
    if card is not None:
        local = not await board.outbound(card)
        task = await secretary.prepare(board, card)
        if not local:
            await skills.review(board, card)
        async with board.session() as db:
            reading = await librarian.outcome(board, db, card)

    if not (reading or task):
        return

    fields = []
    instruction = body = ""
    if reading:
        body, info = reading
        agent, role = info["agent_id"], librarian.SOURCE
        local |= info["privacy_mode"] == "local_only"
        fields.extend(librarian.DOC_FIELDS)
        if info["trigger"] == "conversation":
            fields.extend(librarian.MEMORY_FIELDS)
            instruction = librarian.LIBRARIAN_INSTRUCTIONS
        else:
            instruction = librarian.DOC_INSTRUCTIONS
    if task:
        context, placement = task
        if not reading:
            agent, role = placement["agent_id"], secretary.SOURCE
        instruction += secretary.INSTRUCTIONS
        if "projects" in placement:
            instruction += secretary.PLACEMENT_RULES
        fields.extend(secretary.FIELDS)
        body += ("\n" if body else "") + json.dumps(context, ensure_ascii=False)

    # The generation step checks each attempt. Keep its parsed rows so a
    # malformed sibling never costs another model call or a second parse.
    notes = update = None

    def validate(text):
        nonlocal notes, update
        records = read_records(text, fields, job=role)
        notes = librarian.from_records(records, info, owner) if reading else None
        update = secretary.from_records(records, placement) if task else None
        if not (notes or update):
            raise ValueError("記録できる項目がありません")

    answer = await direct.generate_text(
        board, str(owner), agent, info.get("project_id") if reading else None, instruction, body,
        role=role, local_only=local, difficulty="light", validate_output=validate, max_characters=60000)
    if update:
        async with board.session() as db:
            await secretary.apply(db, card, placement, update)
            await db.commit()
    if notes:
        return await librarian.apply(board, owner, entry_id, info, notes)


async def steward(board, owner, project_id, cursor, selection):
    from src.services.project_steward_service import ProjectStewardService
    from src.services.outbound_privacy_service import effective_privacy_mode

    async def run(**kwargs):
        agent, _ = await board._assignees.agent(board.config, str(owner))
        if str(kwargs["owner_user_id"]) != str(owner):
            raise PermissionError("案件の持ち主が変わりました")
        local = effective_privacy_mode(board.config, project_metadata=kwargs["project"].project_metadata) != "direct"
        answer = await direct.generate_text(
            board, str(owner), agent, str(project_id), kwargs["system_prompt"], kwargs["prompt"],
            local_only=local, difficulty="light", max_characters=60000)
        return answer["text"]

    service = ProjectStewardService(config=board.config, session_factory=board.db.get_session, agent_runner=run)
    return await service.run(project_id=project_id, cursor=cursor, selection_state=selection)
