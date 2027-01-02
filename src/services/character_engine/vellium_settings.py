"""Owner binding settings for the Vellium 49be0c0 gates.

The session and character IDs come from the authorized subject, never from
the policy payload. The host checks eligibility before scheduling any work.
Rust resolves the same layers again when building a projection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from .models import Policy

Mode = Literal["lightweight", "balanced", "advanced"]
Subsystem = Literal[
    "personality", "memory", "emotions", "relationships", "beliefs", "goals", "reflection", "development",
]


ANALYSIS_EVERY_TURNS = 1
REFLECTION_EVERY_MESSAGES = 16


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Layer(_Settings):
    # The existing, explicit owner opt-in (Policy.enabled) remains mandatory.
    # Missing nested gates keep the behavior of already opted-in bindings.
    enabled: bool = True
    subsystems: dict[Subsystem, bool] = Field(default_factory=dict)


class _Engine(_Layer):
    mode: Mode = "balanced"
    # Owner-wide, like the original user settings: new chats of a roleplay character start enabled.
    enableForNewChats: bool = True
    runInLightRp: bool = False
    # 0 uses the cadence of the effective mode (config.ts modeCadence).
    analysisEveryTurns: int = Field(default=0, ge=0, le=20)
    reflectionEveryMessages: int = Field(default=0, ge=0, le=500)
    contextTokenBudget: int = Field(default=700, ge=120, le=4000)
    retrievalTopK: int = Field(default=6, ge=1, le=20)
    memoryCapacity: int = Field(default=400, ge=40, le=20000)
    recencyHalfLifeMessages: int = Field(default=120, ge=10, le=100000)
    consolidationEnabled: bool = True
    consolidationMinAgeMessages: int = Field(default=24, ge=0, le=100000)
    minMemoryImportance: float = Field(default=0.3, ge=0, le=0.95)
    forgettingRate: float = Field(default=0.5, ge=0, le=1)
    emotionSensitivity: float = Field(default=1, ge=0.25, le=2)
    developmentRate: float = Field(default=1, ge=0, le=2)
    maxTraitDrift: float = Field(default=0.25, ge=0, le=0.5)
    messagesPerStoryHour: float = Field(default=4, ge=0, le=60)
    # Feelings also settle with the real hours between two messages.
    realTimeDecay: bool = False
    # advanced mode: how long a reply waits for the provisional reaction.
    preAnalysisTimeoutMs: int = Field(default=8000, ge=1000, le=60000)
    analysisMaxTokens: int = Field(default=1400, ge=256, le=8000)
    weights: dict[Literal["semantic", "lexical", "importance", "recency", "emotional", "entity", "scene", "unresolved"],
                  Annotated[float, Field(ge=0, le=2)]] = Field(default_factory=dict)


Axis = Literal["valence", "arousal", "dominance", "energy", "stress", "happiness", "sadness", "anger", "fear",
               "anxiety", "affection", "jealousy", "embarrassment", "excitement", "frustration", "loneliness",
               "curiosity", "boredom"]


class _Profile(_Layer):
    inertia: float = Field(default=0.35, ge=0, le=1)
    forgiveness: float = Field(default=0.5, ge=0, le=1)
    thinSkin: float = Field(default=0.5, ge=0, le=1)
    baseline: dict[Axis, Annotated[float, Field(ge=-1, le=1)]] = Field(default_factory=dict)
    sensitivity: dict[Axis, Annotated[float, Field(ge=0.2, le=2.5)]] = Field(default_factory=dict)
    values: list[Annotated[str, Field(max_length=160)]] = Field(default_factory=list, max_length=12)


class _Session(_Layer):
    mode: Mode | None = None
    lightRp: bool | None = None


class PromptBlock(_Settings):
    id: str = Field(default="", max_length=128)
    kind: Literal["system", "jailbreak", "character", "author_note", "lore", "scene", "history"]
    enabled: bool = True
    order: int = 0
    content: str = Field(default="", max_length=16384)


class CharacterTools(_Settings):
    """Owner allowlist for one character (profile layer). Everything is off by default.

    Direct tools are read-only; only ``web_search`` exists. Delegation sends work
    to the owner's agents after the owner approves each request. The limits match
    the native contract (tools.rs): requests per trailing day, the minimum interval
    and the daily token budget, which each request reserves an equal share of.
    """

    allowed: list[Literal["web_search"]] = Field(default_factory=list, max_length=1)
    delegation: bool = False
    delegation_limit: int = Field(default=0, ge=0, le=20)
    min_interval_secs: int = Field(default=0, ge=0, le=7 * 86400)
    delegation_budget: int = Field(default=0, ge=0, le=10_000_000)


class VelliumSettings(_Settings):
    pureChatSystemPrompt: str | None = Field(default=None, max_length=16384)
    defaultSystemPrompt: str | None = Field(default=None, max_length=16384)
    authorNote: str = Field(default="", max_length=4096)
    responseLanguage: str = Field(default="", max_length=80)
    promptStack: list[PromptBlock] | None = Field(default=None, max_length=64)

    def prompt_fields(self):
        return self.model_dump(exclude={"engine", "profile", "session", "chatMode"}, exclude_none=True)

    chatMode: Literal["rp", "light_rp", "pure_chat"] = "rp"
    engine: _Engine = Field(default_factory=_Engine)
    profile: _Profile = Field(default_factory=_Profile)
    session: _Session = Field(default_factory=_Session)


def is_active(policy: Policy) -> bool:
    """Master and conversation switches, independent of the speaker's attendance."""
    config = policy.vellium
    if (policy.engine != "vellium" or not policy.enabled or not config.engine.enabled
            or not config.session.enabled or config.chatMode == "pure_chat"):
        return False
    if config.chatMode == "light_rp":
        override = config.session.lightRp
        return config.engine.runInLightRp if override is None else override
    return True


def _engine_flags(policy: Policy) -> dict[str, bool]:
    flags = {key: policy.vellium.engine.subsystems.get(key, True) for key in get_args(Subsystem)}
    # The original owner-level development control is an upper bound.
    flags["development"] = policy.development_enabled and flags["development"]
    return flags


def allowed_subsystems(policy: Policy) -> set[str]:
    config = policy.vellium
    if not is_active(policy) or not config.profile.enabled or not policy.present:
        return set()
    enabled = {
        key for key, allowed in _engine_flags(policy).items()
        if allowed and config.profile.subsystems.get(key, True) and config.session.subsystems.get(key, True)
    }
    if "memory" not in enabled:
        enabled.difference_update({"reflection", "development"})
    return enabled


def has_context(policy: Policy) -> bool:
    return bool(allowed_subsystems(policy))


def can_analyze(policy: Policy) -> bool:
    return bool(allowed_subsystems(policy) - {"personality"})


def window_settings(policy: Policy, character_id: UUID, session_id: UUID) -> dict:
    """Build native wire fields without accepting binding IDs or arbitrary provider settings."""
    config = policy.vellium
    engine = config.engine.model_dump()
    # The upstream automatic cadence (balanced: every 2 replies, reflection every 40
    # messages) leaves a short chat with no visible change. Unset values follow this
    # host's per-turn cadence; lightweight and explicit values keep the original.
    if (config.session.mode or config.engine.mode) != "lightweight":
        engine["analysisEveryTurns"] = engine["analysisEveryTurns"] or ANALYSIS_EVERY_TURNS
        engine["reflectionEveryMessages"] = engine["reflectionEveryMessages"] or REFLECTION_EVERY_MESSAGES
    return {
        "chatMode": config.chatMode,
        "engine": {
            **engine,
            "enabled": policy.engine == "vellium" and policy.enabled and config.engine.enabled,
            "subsystems": _engine_flags(policy),
        },
        "profile": {
            **config.profile.model_dump(),
            "characterId": str(character_id),
            "traits": {key: value / 100 for key, value in policy.traits.items()},
            "lockedTraits": list(policy.locked_traits),
        },
        "session": {
            **config.session.model_dump(),
            "chatId": str(session_id),
            "absentCharacterIds": [] if policy.present else [str(character_id)],
        },
    }
