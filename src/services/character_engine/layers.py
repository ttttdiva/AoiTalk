"""Vellium 49be0c0 settings scopes (server/modules/characterEngine/config.ts).

The original keeps engine settings per user (settings.characterEngine), one
profile per character shared by every chat (ce_profiles) and session settings
per chat (ce_sessions). AoiTalk scopes the first two to the conversation owner:
the engine layer applies to all of the owner's chats, the profile to every chat
of that owner with the character. The binding keeps the session layer.

Until the owner first saves a layer, a binding keeps the copy stored in its own
policy, so bindings created before this table existed behave as before.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Column, DateTime, ForeignKey, String, Text, Uuid, select

from ...memory.models import Base
from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .models import Binding, Policy, utc_now
from .vellium_settings import CharacterTools


# Set only by the existing-character migration; the owner's first save removes it.
MIGRATION_MARK = "_migration"


class OwnerLayer(Base):
    __tablename__ = "character_engine_owner_settings"

    owner_id = Column(String(128), primary_key=True)
    config = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_engine_owner/{self.owner_id}"


class ProfileLayer(Base):
    __tablename__ = "character_engine_profiles"

    owner_id = Column(String(128), primary_key=True)
    character_id = Column(Uuid, ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True)
    config = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_engine_profile/{self.owner_id}/{self.character_id}"


def _read(row):
    return dict(decrypt_json_value_if_needed(row.config, aad=row.key)) if row is not None else None


def _write(row, value):
    row.config = encrypt_json_value(value, aad=row.key)
    row.updated_at = utc_now()


@dataclass(frozen=True)
class Layers:
    engine: dict[str, Any] | None
    profile: dict[str, Any] | None


# settings.ts: the instructions and the reply language are user settings, like the engine.
PROMPTS = ("defaultSystemPrompt", "pureChatSystemPrompt", "promptStack", "responseLanguage")


def engine_layer(policy: Policy) -> dict[str, Any]:
    return {"engine": policy.vellium.engine.model_dump(), "prompt": policy.vellium.model_dump(include=set(PROMPTS))}


def _with_prompt(engine: dict[str, Any] | None) -> dict[str, Any] | None:
    # A layer saved before it held the instructions has the original ones.
    if engine is None or "prompt" in engine:
        return engine
    return {**engine, "prompt": engine_layer(Policy())["prompt"]}


def profile_layer(policy: Policy) -> dict[str, Any]:
    return {"profile": policy.vellium.profile.model_dump(), "traits": dict(policy.traits),
            "locked_traits": list(policy.locked_traits), "tools": policy.tools.model_dump()}


def _adopted(engine: dict[str, Any] | None) -> dict[str, Any] | None:
    # The migration filled enableForNewChats with the former default (off). The
    # owner never chose it; their first save drops the mark and is taken as is.
    if engine is None or MIGRATION_MARK not in engine:
        return engine
    return {**engine, "engine": {**engine["engine"], "enableForNewChats": True}}


def default_policy(current: "Layers") -> Policy | None:
    """The state of a roleplay chat the owner has not configured; None when they turned it off.

    Personality develops and analysis runs without further setup, like the original
    with its user setting ``enableForNewChats``.
    """
    policy = Policy.model_validate(merge(
        Policy(enabled=True, engine="vellium", development_enabled=True, analyze_automatically=True).model_dump(),
        current))
    engine = policy.vellium.engine
    return policy if engine.enabled and engine.enableForNewChats else None


def _with_tools(profile: dict[str, Any] | None) -> dict[str, Any] | None:
    # A profile saved before character tools existed allows none of them.
    if profile is None or "tools" in profile:
        return profile
    return {**profile, "tools": CharacterTools().model_dump()}


def merge(stored: dict[str, Any], layers: Layers | None) -> dict[str, Any]:
    """Apply the shared layers to a decrypted binding policy (a plain dict)."""
    if layers is None:
        return stored
    fields = dict(stored)
    vellium = dict(fields.get("vellium") or {})
    if layers.engine is not None:
        vellium["engine"] = layers.engine["engine"]
        vellium.update(layers.engine.get("prompt") or {})
    if layers.profile is not None:
        vellium["profile"] = layers.profile["profile"]
        fields["tools"] = _with_tools(layers.profile)["tools"]
        if fields.get("engine") == "vellium":
            # The classic engine keeps its per-conversation personality values.
            fields["traits"] = layers.profile["traits"]
            fields["locked_traits"] = layers.profile["locked_traits"]
    fields["vellium"] = vellium
    return fields


async def load(db, owner_id: str, character_id: UUID, *, lock: bool = False) -> Layers:
    def query(model, *where):
        q = select(model).where(*where)
        return q.with_for_update() if lock else q
    owner = (await db.execute(query(OwnerLayer, OwnerLayer.owner_id == owner_id))).scalar_one_or_none()
    profile = (await db.execute(query(
        ProfileLayer, ProfileLayer.owner_id == owner_id, ProfileLayer.character_id == character_id,
    ))).scalar_one_or_none()
    return Layers(_adopted(_read(owner)), _read(profile))


async def save(db, owner_id: str, character_id: UUID, policy: Policy) -> tuple[bool, bool]:
    """Upsert the shared layers that differ from what is stored. Returns (engine, profile) changed."""
    current = await load(db, owner_id, character_id, lock=True)
    changed = []
    for model, value, previous, keys in (
        (OwnerLayer, engine_layer(policy), _with_prompt(current.engine), {"owner_id": owner_id}),
        (ProfileLayer, profile_layer(policy), _with_tools(current.profile),
         {"owner_id": owner_id, "character_id": character_id}),
    ):
        if previous is not None:
            previous = {key: item for key, item in previous.items() if key != MIGRATION_MARK}
        if value == previous:
            changed.append(False)
            continue
        row = await db.get(model, tuple(keys.values()) if len(keys) > 1 else owner_id)
        if row is None:
            row = model(**keys)
            db.add(row)
        _write(row, value)
        changed.append(True)
    return changed[0], changed[1]


async def affected(db, owner_id: str, character_id: UUID, *, engine: bool, profile: bool, exclude: Binding):
    """Other bindings of the owner whose effective settings changed, locked for re-projection."""
    if not engine and not profile:
        return []
    query = select(Binding).where(Binding.owner_id == owner_id)
    if not engine:
        query = query.where(Binding.character_id == character_id)
    rows = (await db.execute(query.order_by(Binding.session_id, Binding.character_id).with_for_update())).scalars()
    return [row for row in rows if (row.session_id, row.character_id) != (exclude.session_id, exclude.character_id)]
