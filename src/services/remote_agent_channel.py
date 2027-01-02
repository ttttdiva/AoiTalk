"""A bound remote conversation. Only an answer correlated to the supplied marker may be returned."""
from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Protocol

from src.jobs.types import FailureClass


class RemoteAgentError(Exception):
    def __init__(self, failure: FailureClass, message: str, *, owner_action: str | None = None):
        super().__init__(message)
        self.failure = failure
        self.owner_action = owner_action


class RemoteDispatchRejected(RemoteAgentError):
    """This send did not reach the worker. Never use for uncertain delivery."""


class RemoteMessageTooLong(RemoteDispatchRejected):
    """The provider rejected the message length before delivery."""


class RemoteAgentChannel(Protocol):
    connector_id: str

    def session(self, deadline: float) -> AbstractAsyncContextManager: ...

    async def check_ready(self) -> None: ...

    async def send(self, prompt: str, *, attachments: list[dict] | None, use_connector: bool) -> None: ...

    async def receive(self, marker: str) -> str | None:
        """Return the completed answer, None while pending, or raise RemoteAgentError."""
        ...

    async def cancel(self, marker: str) -> None:
        """Cancel only a confirmed matching turn if the service supports it."""
        ...
