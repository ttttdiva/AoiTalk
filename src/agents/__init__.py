"""Specialized agents used by the current runtime."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .base import BaseAgent
    # edition:personal begin media
    from .media_agent import MediaAgent
    # edition:personal end media
    from .project_management_agent import ProjectManagementAgent

__all__ = [
    "BaseAgent",
    # edition:personal begin media
    "MediaAgent",
    # edition:personal end media
    "ProjectManagementAgent",
]

_AGENT_MODULES = {
    "BaseAgent": "base",
    # edition:personal begin media
    "MediaAgent": "media_agent",
    # edition:personal end media
    "ProjectManagementAgent": "project_management_agent",
}


def __getattr__(name: str):
    module_name = _AGENT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{module_name}"), name)
    globals()[name] = value
    return value
