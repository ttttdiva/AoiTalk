"""Owner commands for the current authenticated character and transcript."""

from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import Trait
from .vellium_settings import Axis

Dimension = Literal["trust", "affection", "attachment", "respect", "attraction", "comfort", "familiarity",
                    "resentment", "suspicion", "fear", "loyalty", "rivalry"]
Value = Annotated[float, Field(strict=True, ge=-1, le=1)]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Relation(Command):
    target: str = Field(min_length=1, max_length=80, pattern=r"\S")
    name: str = Field(default="", max_length=80)
    values: dict[Dimension, Value] = Field(min_length=1)


class Remove(Command):
    table: Literal["memories", "beliefs", "goals"]
    id: str = Field(min_length=1, max_length=1024)


class Update(Command):
    """Inspector edit of one row (原版 PATCH memories/beliefs/goals). The Rust port
    normalizes the fields like service.ts and ignores unknown or invalid values."""
    table: Literal["memories", "beliefs", "goals"]
    id: str = Field(min_length=1, max_length=1024)
    fields: dict[str, Any] = Field(min_length=1, max_length=16)


def valid_key(value):
    parts = value.split(".")
    if len(parts) == 2:
        return (parts[0] == "emotion" and parts[1] in get_args(Axis)
                or parts[0] == "trait" and parts[1] in get_args(Trait))
    return (len(parts) == 3 and parts[0] == "relationship" and 0 < len(parts[1].strip()) <= 80
            and parts[2] in get_args(Dimension))


class CharacterControl(Command):
    emotions: dict[Axis, Value] | None = Field(default=None, min_length=1)
    relationship: Relation | None = None
    traits: dict[Trait, Annotated[float, Field(ge=0, le=1)]] | None = Field(default=None, min_length=1)
    frozen: list[str] | None = Field(default=None, max_length=80)
    remove: Remove | None = None
    update: Update | None = None
    reset: Literal["memory", "reflection", "beliefs", "goals", "emotions", "relationships", "development"] | None = None

    @model_validator(mode="after")
    def check(self):
        if len(self.model_dump(exclude_none=True)) != 1:
            raise ValueError("select one state operation")
        if self.frozen is not None and (len(set(self.frozen)) != len(self.frozen)
                                        or not all(map(valid_key, self.frozen))):
            raise ValueError("invalid frozen keys")
        return self
