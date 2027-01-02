from datetime import datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from pydantic import BaseModel, Field, field_validator, model_validator


EVENT_FILTERS = {
    'chat.message': {'conversation_id', 'message_id'},
    'card.started': {'card_id', 'status'},
    'card.completed': {'card_id', 'status'},
    'card.failed': {'card_id', 'status'},
    'task.changed': {'task_id', 'activity_type'},
    'project.changed': {'project_id', 'change'},
    'external.event': set(),
}


class ScheduleTrigger(BaseModel):
    kind: Literal['schedule'] = 'schedule'
    mode: Literal['once', 'interval', 'daily', 'weekly', 'monthly', 'cron']
    timezone: str = 'Asia/Tokyo'
    at: datetime | None = None
    time: str | None = None
    interval_minutes: int | None = Field(default=None, ge=1, le=525600)
    weekdays: list[int] | None = None
    month_day: int | None = None
    cron: str | None = None
    window_start: str | None = None
    window_end: str | None = None

    @field_validator('timezone')
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError('unknown timezone') from exc
        return value

    @field_validator('time', 'window_start', 'window_end')
    @classmethod
    def valid_time(cls, value):
        if value is not None:
            import re
            if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
                raise ValueError('time must be HH:MM')
        return value

    @model_validator(mode='after')
    def validate_mode(self):
        if self.at is not None and (self.at.tzinfo is None or self.at.utcoffset() is None):
            raise ValueError('at must include a timezone')
        if self.mode == 'once' and self.at is None:
            raise ValueError('once requires at')
        if self.mode == 'interval' and self.interval_minutes is None:
            raise ValueError('interval requires interval_minutes')
        if self.mode in ('daily', 'weekly', 'monthly') and self.time is None:
            raise ValueError('recurrence requires time')
        if self.mode == 'weekly' and (not self.weekdays or any(day < 0 or day > 6 for day in self.weekdays)):
            raise ValueError('weekly requires weekdays 0-6')
        if self.mode == 'monthly' and (self.month_day is None or self.month_day == 0 or self.month_day < -1 or self.month_day > 31):
            raise ValueError('monthly requires month_day 1-31 or -1')
        if self.mode == 'cron' and (not self.cron or len(self.cron.split()) != 5 or not croniter.is_valid(self.cron)):
            raise ValueError('cron requires a valid five-field expression')
        if bool(self.window_start) != bool(self.window_end):
            raise ValueError('both window_start and window_end are required')
        return self


class EventTrigger(BaseModel):
    kind: Literal['event'] = 'event'
    event_type: Literal['chat.message', 'card.started', 'card.completed', 'card.failed', 'task.changed', 'project.changed', 'external.event']
    filters: dict[str, str] = Field(default_factory=dict)
    semantic_condition: str | None = Field(default=None, min_length=1, max_length=4000)

    @model_validator(mode='after')
    def validate_filters(self):
        if not self.filters.keys() <= EVENT_FILTERS[self.event_type]:
            raise ValueError('unknown event filter')
        if any(not value.strip() or len(value) > 200 for value in self.filters.values()):
            raise ValueError('invalid event filter value')
        if self.semantic_condition is not None and not self.semantic_condition.strip():
            raise ValueError('semantic condition must have text')
        return self


class TaskTrigger(BaseModel):
    kind: Literal['task'] = 'task'
    task_id: UUID | None = None


class AutomationStep(BaseModel):
    """A bounded, predeclared operation; never model-generated shell at runtime."""
    kind: Literal["ai", "procedure"]
    instruction: str = Field(default="", max_length=20000)
    procedure: str | None = Field(default=None, max_length=160)
    parameters: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_step(self):
        if self.kind == "ai" and (not self.instruction.strip() or self.procedure or self.parameters):
            raise ValueError("AI requires an instruction and no procedure parameters")
        if self.kind == "procedure" and (not self.procedure or self.instruction):
            raise ValueError("procedure requires a registered operation")
        return self


class AutomationInput(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    goal: str = Field(min_length=1, max_length=20000)
    # A card of the kanban unless the definition asks for a direct run.
    execution_mode: Literal["card", "direct"] = "card"
    steps: list[AutomationStep] = Field(default_factory=list, max_length=12)
    enabled: bool = True
    agent_id: UUID | None = None
    project_id: UUID | None = None
    trigger: ScheduleTrigger | EventTrigger | TaskTrigger = Field(discriminator='kind')
    missed_policy: Literal['skip', 'run_latest'] = 'run_latest'
    overlap_policy: Literal['skip', 'wait'] = 'skip'
    notify: Literal['none', 'failure', 'all'] = 'failure'

    @model_validator(mode='after')
    def steps_need_direct_mode(self):
        if self.execution_mode == "card" and self.steps:
            raise ValueError("direct steps require direct execution mode")
        return self


class AutomationRunView(BaseModel):
    id: UUID
    state: str
    source: str
    scheduled_for: datetime | None = None
    created_at: datetime
    finished_at: datetime | None = None
    card_id: UUID | None = None
    card_status: str | None = None
    error: str | None = None
    attempts: int = 0
    execution_mode: str | None = None
    result: dict | None = None


class AutomationView(AutomationInput):
    id: UUID
    system_key: str | None = None
    next_run_at: datetime | None = None
    last_run: AutomationRunView | None = None
    last_card_id: UUID | None = None
    management_url: str | None = None
