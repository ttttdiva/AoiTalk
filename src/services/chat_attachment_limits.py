"""Budgets for inline model input and attachment search."""

import os
from pathlib import Path

MAX_CHAT_ATTACHMENTS = 12
MAX_CHAT_ATTACHMENT_BYTES = 100 * 1024 * 1024


def read_inline_media(path: Path) -> bytes | None:
    """Large uploads stay on disk. Bound the read even if the file grows."""
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > MAX_CHAT_ATTACHMENT_BYTES:
            return None
        data = stream.read(size + 1)
        return data if len(data) == size else None
