"""Distinguish closed HTTP channels from I/O errors in application code."""

from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send


_INPUT_CLOSED = "aoitalk.input_closed"


class ResponseCleanup(BackgroundTask):
    """A resource release, safe and required even if sending the response fails."""


class _OutputClosed(ClientDisconnect):
    """Only the Rust response channel can mark a failed send."""


def client_gone(scope: Scope, exc: BaseException) -> bool:
    # On ASGI 2.4 StreamingResponse also translates errors raised by the
    # *producer* into ClientDisconnect. A lost channel needs independent proof.
    return scope["type"] == "http" and (
        isinstance(exc, _OutputClosed)
        or (
            isinstance(exc, ClientDisconnect)
            and scope.get(_INPUT_CLOSED) is True
            and not isinstance(exc.__context__, OSError)
            and not isinstance(exc.__cause__, OSError)
        )
    )


def track_connection(scope: Scope, receive: Receive, send: Send) -> tuple[Receive, Send]:
    if scope["type"] != "http":
        return receive, send

    async def read():
        frame = await receive()
        if frame["type"] == "http.disconnect":
            scope[_INPUT_CLOSED] = True
        return frame

    async def write(frame):
        try:
            await send(frame)
        except OSError as exc:
            # Exchange.send maps a dropped Axum receiver to a broken pipe.
            raise _OutputClosed() from exc

    return read, write
