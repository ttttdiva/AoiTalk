"""Only source identity and operational metadata are indexed. Bodies use row-bound field encryption."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, Text, Uuid, text

from ...memory.models import Base
from ...security.field_crypto import decrypt_json_value_if_needed, encrypt_json_value
from .vellium_settings import CharacterTools, VelliumSettings


def utc_now():
    return datetime.now(UTC).replace(tzinfo=None)


Trait = Literal["openness", "conscientiousness", "extraversion", "agreeableness", "neuroticism"]


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    engine: Literal["classic", "vellium"] = "classic"
    vellium: VelliumSettings = Field(default_factory=VelliumSettings)
    analysis_model: str = Field(default="", max_length=256)
    enabled: bool = False
    present: bool = True
    traits: dict[Trait, Annotated[int, Field(ge=0, le=100)]] = Field(default_factory=dict)
    locked_traits: list[Trait] = Field(default_factory=list, max_length=5)
    development_enabled: bool = False
    budget_chars: int = Field(default=1200, ge=0, le=8192)
    analyze_automatically: bool = False
    interval: int = Field(default=2, ge=1, le=32)
    # Shared by every chat of the owner with this character (profile layer).
    tools: CharacterTools = Field(default_factory=CharacterTools)


class Binding(Base):
    __tablename__ = "character_engine_bindings"

    session_id = Column(Uuid, ForeignKey("conversation_sessions.id", ondelete="CASCADE"), primary_key=True)
    character_id = Column(Uuid, ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True)
    owner_id = Column(String(128), nullable=False)
    generation = Column(BigInteger, nullable=False)
    # Last change made by the owner. An in-flight helper completion is not an
    # attendance edit and must not discard the following accepted conversation turn.
    control_generation = Column(BigInteger, nullable=False, server_default=text("0"))
    policy = Column(Text, nullable=False)
    analysis_status = Column(String(32), nullable=False)
    updated_at = Column(DateTime, nullable=False)

    @property
    def key(self):
        return f"character_engine/{self.owner_id}/{self.session_id}/{self.character_id}"

    def read_policy(self) -> Policy:
        from .layers import merge

        fields = dict(decrypt_json_value_if_needed(self.policy, aad=self.key))
        fields.pop("_controls", None)
        # Owner-wide engine and per-character profile layers, attached by store.binding_for.
        return Policy.model_validate(merge(fields, getattr(self, "shared_layers", None)))

    def controls(self):
        # Server-owned event positions and IDs never enter the editable Policy.
        return decrypt_json_value_if_needed(self.policy, aad=self.key).get("_controls", []) if self.policy else []

    def save_policy(self, policy: Policy, *, controls=None):
        source = policy.model_dump()
        edits = self.controls() if controls is None else controls
        if edits:
            source["_controls"] = edits
        self.policy = encrypt_json_value(source, aad=self.key)

    def save_controls(self, controls: list[dict[str, Any]]):
        """Replace the server-owned entries without rewriting the stored policy fields."""
        source = dict(decrypt_json_value_if_needed(self.policy, aad=self.key))
        source["_controls"] = controls
        self.policy = encrypt_json_value(source, aad=self.key)


class Event(Base):
    __tablename__ = "character_engine_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "character_id"],
            ["character_engine_bindings.session_id", "character_engine_bindings.character_id"],
            ondelete="CASCADE",
        ),
        Index("ix_character_engine_origin", "message_id"),
    )
    session_id = Column(Uuid, primary_key=True)
    character_id = Column(Uuid, primary_key=True)
    message_id = Column(Uuid, ForeignKey("conversation_messages.id", ondelete="CASCADE"), primary_key=True)
    generation = Column(BigInteger, primary_key=True)
    revision = Column(BigInteger, nullable=False)
    kind = Column(String(24), nullable=False)
    observation = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False)

    def _aad(self, binding: Binding):
        return f"{binding.key}/{self.message_id}/{self.revision}/{self.generation}"

    def read(self, binding: Binding) -> dict[str, Any]:
        return decrypt_json_value_if_needed(self.observation, aad=self._aad(binding))

    def save(self, binding: Binding, value: dict[str, Any]):
        self.observation = encrypt_json_value(value, aad=self._aad(binding))
