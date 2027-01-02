"""Size-based usage estimates for transports that report no token counts.

Some web chat transports return only text, so their ``Usage`` stays unmeasured
(``input_known`` / ``output_known`` False).  ``UsageMeter`` records how much
text this Attempt actually sent and received, counting each message once, and
attaches the result to ``Usage.estimated_*`` with ``ESTIMATE_BASIS``.

An estimate is never a measurement: it does not touch ``input_tokens`` /
``output_tokens`` or any ``*_known`` flag, and no budget, quota or billing
decision reads it.  Only sizes are kept; message bodies are never stored.
A reset time or a quota percentage is not an input here, and is never turned
into tokens or money.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from math import ceil
from typing import Any

from ..types import Usage

#: ``ceil(ASCII chars / 3 + other chars / 1.2)`` of the text actually sent or
#: received, and the argument / result size of tool calls the transport itself
#: does not carry.  Each distinct message counts once.
ESTIMATE_BASIS = "text_size_v1"


def text_tokens(text: Any) -> int:
    if not isinstance(text, str) or not text:
        return 0
    from .api_context import text_size

    return text_size(text)[1]


def _record_tokens(record: Mapping[str, Any]) -> tuple[int, int]:
    """(tokens the model wrote as call arguments, tokens it read as the result)."""
    written = text_tokens(record.get("args"))
    size = record.get("result_bytes")
    if type(size) is int and size >= 0:
        # The real serialized size kept by the tool-result store.
        read = ceil(size / 3)
    else:
        read = text_tokens(record.get("result") if record.get("ok") else record.get("error"))
    return written, read


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


class UsageMeter:
    """Counts the text one Attempt exchanged, without keeping any of it."""

    def __init__(self, *, tool_records: Sequence[Mapping[str, Any]] | None = None) -> None:
        self._sent: dict[str, int] = {}
        self._received: dict[str, int] = {}
        # Only for tools whose calls and results never pass through the
        # sent / received text (a native MCP gateway).  When the transport
        # already carries them as text, leave this None so they count once.
        self.tool_records = tool_records
        self.revision = 0

    def sent(self, text: Any, *, key: str | None = None) -> None:
        self._put(self._sent, text, key)

    def received(self, text: Any, *, key: str | None = None) -> None:
        """Record a reply.  The same key replaces an earlier, partial reading."""
        self._put(self._received, text, key)

    def _put(self, bucket: dict[str, int], text: Any, key: str | None) -> None:
        tokens = text_tokens(text)
        if not tokens:
            return
        name = key if key is not None else _key(text)
        if bucket.get(name) != tokens:
            bucket[name] = tokens
            self.revision += 1

    def _tools(self) -> tuple[int, int]:
        written = read = 0
        for record in self.tool_records or ():
            if isinstance(record, Mapping):
                w, r = _record_tokens(record)
                written, read = written + w, read + r
        return written, read

    @property
    def signature(self) -> tuple[int, int]:
        """Changes whenever the estimate can have changed (for sparse progress reports)."""
        return self.revision, len(self.tool_records or ())

    @property
    def input_tokens(self) -> int:
        return sum(self._sent.values()) + self._tools()[1]

    @property
    def output_tokens(self) -> int:
        return sum(self._received.values()) + self._tools()[0]

    def apply(self, usage: Usage) -> Usage:
        """The usage with this exchange attached as an estimate (idempotent)."""
        return usage.with_estimate(input_tokens=self.input_tokens, output_tokens=self.output_tokens,
                                   basis=ESTIMATE_BASIS)

    def progress_usage(self, base: Usage) -> Usage | None:
        """A running-attempt usage carrying the estimate so far, or None if there is none."""
        usage = self.apply(base)
        return usage if usage.estimate_basis is not None else None
