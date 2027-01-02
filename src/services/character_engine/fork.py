"""Vellium forkChat (copyEngineStateForFork) for an AoiTalk conversation fork.

The fork is a new conversation whose messages are copies of one ancestry. Each
speaker's observations, owner edits and the chat's LoreBook list are carried onto
the copied message IDs inside the fork transaction, so the fork reproduces the
same state without another helper call. Only the forking owner's own state is
copied; pending delegations stay with the conversation that requested them.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .models import Binding, Event, utc_now
from .store import EngineError, attach_layers, revision, snapshot, subject

_TABLES = {"memories": "content", "beliefs": "statement", "goals": "title"}


def _remap(value: Any, ids: dict[str, str]) -> Any:
    """Message, memory, belief and goal IDs are UUID strings; replace them everywhere."""
    if isinstance(value, str):
        return ids.get(value, value)
    if isinstance(value, list):
        return [_remap(item, ids) for item in value]
    if isinstance(value, dict):
        return {ids.get(key, key): _remap(item, ids) for key, item in value.items()}
    return value


def _revisions(value: Any, revisions: dict[str, tuple[int, int]]) -> None:
    """depends_on entries name a source by (message_id, revision); keep corrections as-is."""
    if isinstance(value, list):
        for item in value:
            _revisions(item, revisions)
    elif isinstance(value, dict):
        pair = revisions.get(value.get("message_id")) if isinstance(value.get("message_id"), str) else None
        if pair and value.get("revision") == pair[0]:
            value["revision"] = pair[1]
        for item in value.values():
            _revisions(item, revisions)


def _match(source: dict, fork: dict, ids: dict[str, str], found: dict[str, str]) -> bool:
    """Pair rows replayed from the same batches: same mapped anchor, text and kind, in order."""
    grew = False
    taken = set(found.values())
    for table, field in _TABLES.items():
        pool: dict[tuple, list[str]] = {}
        for row in fork[table]:
            if row["id"] not in taken:
                pool.setdefault((row.get("anchorMessageId"), row.get(field), row.get("type")), []).append(row["id"])
        for row in source[table]:
            if row["id"] in found:
                continue
            anchor = row.get("anchorMessageId")
            candidates = pool.get((ids.get(anchor, anchor), row.get(field), row.get("type")))
            if candidates:
                found[row["id"]] = candidates.pop(0)
                grew = True
    return grew


async def copy_for_fork(db, source, forked, pairs) -> None:
    """``pairs`` is the copied ancestry as (source message, new message), oldest first."""
    owner = str(forked.user_id)
    ids = {str(old.id): str(new.id) for old, new in pairs}
    revisions = {str(new.id): (revision(old), revision(new)) for old, new in pairs}
    await db.flush()
    bindings = (await db.scalars(select(Binding).where(
        Binding.session_id == source.id, Binding.owner_id == owner,
    ))).all()
    for binding in bindings:
        await _copy_binding(db, binding, forked, pairs, ids, revisions)

    from .lorebooks import Lorebook, SessionLorebook

    links = (await db.scalars(select(SessionLorebook).join(
        Lorebook, Lorebook.id == SessionLorebook.lorebook_id,
    ).where(SessionLorebook.session_id == source.id, Lorebook.owner_id == owner)
        .order_by(SessionLorebook.position))).all()
    for position, link in enumerate(links):
        db.add(SessionLorebook(session_id=forked.id, lorebook_id=link.lorebook_id, position=position))
    from .chat_context import copy_for_fork as copy_context

    # forkBranch copies the branch's context controls onto the copied message IDs.
    await copy_context(db, source, forked, pairs)
    await _copy_chat_settings(db, source, forked, owner)
    await db.flush()


async def _copy_chat_settings(db, source, forked, owner: str) -> None:
    """Scene and persona belong to the chat, which the original's branches share."""
    from .chats import SessionScene
    from .personas import SessionPersona

    persona = await db.get(SessionPersona, source.id)
    if persona is not None and persona.owner_id == owner:
        db.add(SessionPersona(session_id=forked.id, owner_id=owner, persona_id=persona.persona_id))
    scene = await db.get(SessionScene, source.id)
    if scene is not None and scene.owner_id == owner:
        copy = SessionScene(session_id=forked.id, owner_id=owner)
        copy.payload = encrypt_json_value({"scene": scene.read()}, aad=copy.key)
        copy.updated_at = utc_now()
        db.add(copy)


async def _copy_binding(db, binding, forked, pairs, ids, revisions) -> None:
    from . import vellium
    from .vellium_settings import is_active

    await attach_layers(db, binding)
    raw = dict(decrypt_json_value_if_needed(binding.policy, aad=binding.key)) if binding.policy else {}
    controls = raw.pop("_controls", [])
    twin = Binding(
        session_id=forked.id, character_id=binding.character_id, owner_id=binding.owner_id,
        generation=binding.generation, control_generation=binding.control_generation,
        policy=encrypt_json_value(raw, aad=f"character_engine/{binding.owner_id}/{forked.id}/{binding.character_id}"),
        analysis_status="idle", updated_at=utc_now(),
    )
    db.add(twin)
    await db.flush()
    await attach_layers(db, twin)

    rows = {old.id: (old, new) for old, new in pairs}
    events = (await db.scalars(select(Event).where(
        Event.session_id == binding.session_id, Event.character_id == binding.character_id,
        Event.message_id.in_(list(rows)),
    ).order_by(Event.generation, Event.message_id))).all()
    copies = []
    for event in events:
        old, new = rows[event.message_id]
        before, after = revision(old), revision(new)
        value = _remap(event.read(binding), ids)
        _revisions(value, revisions)
        analysis = value.get("analysis")
        if isinstance(analysis, dict) and analysis.get("source_revision") == before:
            analysis["source_revision"] = after
        copy = Event(
            session_id=forked.id, character_id=binding.character_id, message_id=new.id,
            generation=event.generation, revision=after if event.revision == before else event.revision,
            kind=event.kind, created_at=event.created_at,
        )
        copy.save(twin, value)
        db.add(copy)
        copies.append((copy, value))
    await db.flush()

    policy = binding.read_policy()
    found: dict[str, str] = {}
    inherited = []
    if policy.engine == "vellium" and controls:
        source_data = await snapshot(db, binding, path=set(rows))
        try:
            old_visible = source_data.project()["visible_message_ids"]
        except ValueError:
            old_visible = []
        new_visible = [ids[key] for key in old_visible]
        for edit, position, exact in vellium.placed_controls(controls, old_visible, source_data.originals):
            # 原版は anchor のない手動状態を position <= フォーク位置 なら引き継ぐ。
            if exact or edit["position"] <= len(old_visible):
                inherited.append({**edit, "position": position,
                                  "scope": vellium.control_scope(new_visible[:position])})
        if is_active(policy) and policy.enabled:
            try:
                person = await subject(db, binding.session_id, binding.owner_id, binding.character_id)
                fork_person = await subject(db, forked.id, twin.owner_id, twin.character_id)
            except EngineError:
                person = None
            if person is not None:
                keep = [edit for edit in inherited if not edit.get("remove")]
                old_view = vellium.window(source_data, person, binding)
                old_rows = vellium.Window({**old_view.request, "controls": [
                    {**edit, "position": p} for edit, p, exact in vellium.placed_controls(controls, old_visible,
                                                                                         source_data.originals)
                    if not edit.get("remove") and (exact or edit["position"] <= len(old_visible))
                ]}, old_view.visible).run()["data"]
                fork_data = await snapshot(db, twin)
                base_batches, base_recalls = fork_data.batches, fork_data.recalls
                # Reflection and contradiction links name earlier rows; resolve them in rounds.
                for _ in range(8):
                    fork_data.batches = _remap(base_batches, found)
                    fork_data.recalls = _remap(base_recalls, found)
                    new_view = vellium.window(fork_data, fork_person, twin)
                    new_rows = vellium.Window({**new_view.request, "controls": [
                        {**edit, "position": edit["position"]} for edit in keep]}, new_view.visible).run()["data"]
                    if not _match(old_rows, new_rows, ids, found):
                        break
    if inherited:
        raw["_controls"] = _remap(inherited, found)
    twin.policy = encrypt_json_value(raw, aad=twin.key)
    if found:
        for copy, value in copies:
            copy.save(twin, _remap(value, found))
    await db.flush()
    if policy.engine == "vellium" and is_active(policy) and policy.enabled:
        try:
            fork_person = await subject(db, forked.id, twin.owner_id, twin.character_id)
        except EngineError:
            return
        await attach_layers(db, twin)
        await vellium.save(db, fork_person, twin, await snapshot(db, twin))
