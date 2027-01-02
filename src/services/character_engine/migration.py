"""Bring existing AoiTalk characters into the Vellium engine without touching their definitions.

AoiTalk `characters` stays the canonical card, voice, portrait and rig owner. The engine
side consists of the owner-scoped layers (layers.py): one engine layer per conversation
owner and one profile per owner and roleplay character the owner talks to. Bindings are
not created here: like the original, existing chats keep their state until the owner
enables the engine for them, and `enableForNewChats` decides new chats.

A layer is created only when it is missing and every stored binding copy agrees, so no
existing binding changes behavior. Rows carry MIGRATION_MARK. Rollback deletes exactly the
created rows whose ciphertext is unchanged since this migration (an owner edit keeps them).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import select

from ...memory.models import ConversationSession as Session
from ...models.ecc_models import Character
from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .layers import MIGRATION_MARK, OwnerLayer, ProfileLayer, engine_layer, profile_layer
from .models import Binding, Policy, utc_now

VERSION = "vellium-characters-v1"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _unique(values: list[dict]) -> tuple[dict | None, bool]:
    distinct = []
    for value in values:
        if value not in distinct:
            distinct.append(value)
    return (distinct[0] if distinct else None), len(distinct) > 1


async def inventory(db) -> dict[str, Any]:
    characters = (await db.execute(select(
        Character.id, Character.slug, Character.name, Character.character_type, Character.is_enabled,
        Character.voice_engine, Character.voice_id, Character.avatar_image_path,
    ).order_by(Character.slug))).all()
    roleplay = {row.slug: row for row in characters if row.character_type == "roleplay"}
    sessions = (await db.execute(select(
        Session.user_id, Session.character_name, Session.is_group_chat, Session.group_character_names,
    ).where(Session.deleted_at.is_(None)))).all()
    talks: dict[str, set[UUID]] = defaultdict(set)
    modes = {"character": 0, "agent": 0}
    for row in sessions:
        slugs = (row.group_character_names or []) if row.is_group_chat else [row.character_name]
        cast = [roleplay[s] for s in slugs if s in roleplay]
        modes["character" if cast else "agent"] += 1
        for person in cast:
            if row.user_id and person.is_enabled:
                talks[str(row.user_id)].add(person.id)
    by_type: dict[str, int] = defaultdict(int)
    for row in characters:
        by_type[row.character_type or ""] += 1
    return {
        "characters": len(characters), "by_type": dict(sorted(by_type.items())),
        "roleplay_enabled": sum(1 for r in roleplay.values() if r.is_enabled),
        "roleplay_with_voice": sum(1 for r in roleplay.values() if r.voice_engine and r.voice_id),
        "roleplay_with_avatar": sum(1 for r in roleplay.values() if r.avatar_image_path),
        "sessions": modes, "talks": {owner: sorted(ids, key=str) for owner, ids in sorted(talks.items())},
    }


async def plan(db, *, owner: str | None = None, enable_new_chats: bool = False) -> dict[str, Any]:
    found = await inventory(db)
    talks = {k: v for k, v in found["talks"].items() if owner is None or k == owner}
    bindings: dict[str, list[Binding]] = defaultdict(list)
    query = select(Binding)
    if owner is not None:
        query = query.where(Binding.owner_id == owner)
    for row in (await db.execute(query)).scalars():
        bindings[row.owner_id].append(row)
    owners = set(talks) | set(bindings)
    existing_owner = set((await db.execute(select(OwnerLayer.owner_id).where(
        OwnerLayer.owner_id.in_(owners)))).scalars()) if owners else set()
    existing_profile = set((await db.execute(select(ProfileLayer.owner_id, ProfileLayer.character_id).where(
        ProfileLayer.owner_id.in_(owners)))).all()) if owners else set()
    actions, conflicts = [], []
    for who in sorted(owners):
        copies = [row.read_policy() for row in bindings[who]]
        vellium = [(row, p) for row, p in zip(bindings[who], copies, strict=True) if p.engine == "vellium"]
        if who not in existing_owner:
            value, conflict = _unique([engine_layer(p) for _, p in vellium])
            if conflict:
                conflicts.append({"owner_id": who, "layer": "engine"})
            else:
                value = value or engine_layer(Policy())
                if enable_new_chats:
                    value = {"engine": {**value["engine"], "enabled": True, "enableForNewChats": True}}
                actions.append({"layer": "engine", "owner_id": who, "value": value})
        for character_id in sorted(set(talks.get(who, ())) | {row.character_id for row, _ in vellium}, key=str):
            if (who, character_id) in existing_profile:
                continue
            value, conflict = _unique([profile_layer(p) for row, p in vellium if row.character_id == character_id])
            if conflict:
                conflicts.append({"owner_id": who, "character_id": str(character_id), "layer": "profile"})
                continue
            actions.append({"layer": "profile", "owner_id": who, "character_id": str(character_id),
                            "value": value or profile_layer(Policy(engine="vellium"))})
    return {"version": VERSION, "inventory": found, "actions": actions, "conflicts": conflicts}


async def apply(db, planned: dict[str, Any]) -> list[dict[str, str]]:
    """Insert the planned rows in the caller's transaction. Returns the rollback receipt."""
    created = []
    for action in planned["actions"]:
        value = {**action["value"], MIGRATION_MARK: VERSION}
        if action["layer"] == "engine":
            row = OwnerLayer(owner_id=action["owner_id"])
        else:
            row = ProfileLayer(owner_id=action["owner_id"], character_id=UUID(action["character_id"]))
        if await db.get(type(row), (row.owner_id, row.character_id) if action["layer"] == "profile" else row.owner_id):
            continue  # Created concurrently; never overwrite.
        row.config = encrypt_json_value(value, aad=row.key)
        row.updated_at = utc_now()
        db.add(row)
        created.append({k: action[k] for k in ("layer", "owner_id", "character_id") if k in action}
                       | {"sha256": _digest(row.config)})
    await db.flush()
    return created


async def rollback(db, receipt: list[dict[str, str]]) -> dict[str, int]:
    removed = kept = 0
    for item in receipt:
        if item["layer"] == "engine":
            row = await db.get(OwnerLayer, item["owner_id"])
        else:
            row = await db.get(ProfileLayer, (item["owner_id"], UUID(item["character_id"])))
        if row is None:
            continue
        marked = decrypt_json_value_if_needed(row.config, aad=row.key).get(MIGRATION_MARK) == VERSION
        if not marked or _digest(row.config) != item["sha256"]:
            kept += 1  # The owner changed it after the migration.
            continue
        await db.delete(row)
        removed += 1
    await db.flush()
    return {"removed": removed, "kept": kept}
