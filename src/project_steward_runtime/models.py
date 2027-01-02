"""Internal Project Steward schedule; not a user-defined automation format."""
from dataclasses import dataclass, field
from typing import Any


@dataclass
class StewardSchedule:
    name: str = "project_steward"
    description: str = "Projectの変更を確認し、記憶と進捗を整理する"
    interval_minutes: int = 60
    enabled: bool = True
    mode: str = field(default="project_steward", init=False)
    notify_channel: str = "websocket"
    active_hours: dict[str, Any] | None = None
