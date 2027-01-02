"""Small task-local stage marker for native chat recovery timeouts."""
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum


class RecoveryStage(str, Enum):
    START = "start"
    REPOSITORY_LOAD = "repository_load"
    OBSERVATION = "native_observation"
    FALLBACK = "fallback"
    DELIVERY_SAVE = "delivery_save"
    PERSIST_REPLY = "persist_reply"
    LOOKUP_SAVED = "lookup_saved"
    LOOKUP_TURN = "lookup_turn"
    ACKNOWLEDGE = "acknowledge"
    MARK_DELIVERED = "mark_delivered"
    CLOSE = "close"


@dataclass
class RecoveryAttempt:
    stage: RecoveryStage = RecoveryStage.START
    deadline_stage: RecoveryStage | None = None
    exception_stage: RecoveryStage | None = None
    close_timeout_seconds: float | None = None

    def snapshot_deadline(self) -> None:
        self.deadline_stage = self.stage


current_attempt: ContextVar[RecoveryAttempt | None] = ContextVar(
    "native_chat_recovery_attempt", default=None
)

grok_cycle_counts: ContextVar[dict[str, int] | None] = ContextVar(
    "grok_cycle_counts", default=None
)


def mark_stage(stage: RecoveryStage) -> None:
    attempt = current_attempt.get()
    if attempt is not None:
        attempt.stage = stage
