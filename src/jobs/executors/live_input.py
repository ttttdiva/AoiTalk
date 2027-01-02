"""A single subprocess owns its input and receipts. Never persist either with a resume handle."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

from .base import Receipt

from ..types import AttemptHandle, AttemptInput, FailureClass


class LiveTurn:
    def __init__(self, handle: AttemptHandle, attempt: AttemptInput, process: asyncio.subprocess.Process):
        self.handle = handle
        self.attempt = attempt
        self.process = process
        self.ready = False
        self.ended = False
        self.error = ""
        self.pending: dict[str, asyncio.Future[Receipt]] = {}
        self.checkpoint: dict[str, Any] = {}
        self.model: str | None = None
        self.reset_at: float | None = None
        self.first_read = False
        self.notices: list[asyncio.Future] = []
        self.buffer = bytearray()

    def classify_limit(self, failure, reset_at):
        if failure in (FailureClass.RATE_LIMITED, FailureClass.QUOTA_EXHAUSTED):
            if self.reset_at and datetime.now(timezone.utc).timestamp() < self.reset_at < 253402300799:
                reset_at = datetime.fromtimestamp(self.reset_at, timezone.utc)
            if reset_at:
                failure = FailureClass.QUOTA_EXHAUSTED
        return failure, reset_at

    def write(self, frame: dict) -> None:
        stream = self.process.stdin
        if stream is None or stream.is_closing() or self.process.returncode is not None:
            raise BrokenPipeError
        stream.write(json.dumps(frame, ensure_ascii=False).encode() + b"\n")

    def opened(self) -> None:
        if not self.ready and not self.ended:
            self.ready = True
            self.notify({"type": "live", "handle": self.handle})

    def notify(self, event):
        # An event consumer may itself await a delivery. Keep reading stdout.
        callback = self.attempt.on_event
        if callback:
            self.notices.append(asyncio.ensure_future(callback(event)))

    def finish(self, error: str = "") -> None:
        self.ended = True
        self.error = error
        if self.process.stdin:
            self.process.stdin.close()

    def acknowledge(self, key: str, state: Receipt = "read") -> None:
        if key and key == self.attempt.input_id and state == "read" and not self.first_read:
            self.first_read = True
            self.notify({"type": "read", "input_id": key})
        future = self.pending.get(key)
        if future and not future.done():
            future.set_result(state)

    async def deliver(self, key: str, message: str) -> Receipt:
        if key == self.attempt.input_id:
            return "read" if self.first_read else "unsure"
        if key not in self.pending:
            if not self.ready or self.ended or self.process.returncode is not None:
                return "unread"
            self.pending[key] = asyncio.get_running_loop().create_future()
            try:
                self.send(key, message)
            except Exception:
                self.acknowledge(key, "unsure")
        return await asyncio.shield(self.pending[key])

    async def stop(self) -> None:
        self.finish()

    async def close(self) -> None:
        self.finish(self.error)
        for key in list(self.pending):
            self.acknowledge(key, "unsure")
        if self.notices:
            await asyncio.gather(*self.notices, return_exceptions=True)

    def feed(self, chunk: bytes) -> bytes:
        self.buffer.extend(chunk)
        lines = self.buffer.split(b"\n")
        self.buffer = lines.pop()
        output = bytearray()
        for line in lines:
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if isinstance(frame, dict):
                for event in self.receive(frame):
                    output.extend(json.dumps(event, ensure_ascii=False).encode() + b"\n")
        return bytes(output)

    def begin(self, prompt: str) -> None:
        raise NotImplementedError

    def send(self, key: str, message: str) -> None:
        raise NotImplementedError

    def receive(self, frame: dict) -> list[dict[str, Any]]:
        raise NotImplementedError
