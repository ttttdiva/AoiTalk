"""Prepare immutable Job-owned uploads for the Pickle Sheets queue."""
from __future__ import annotations

import codecs
import hashlib
import json
from pathlib import Path
import stat

from src.jobs.types import FailureClass
from src.services.agent_storage import agent_path
from src.services.remote_agent_channel import RemoteAgentError
from src.services.document_workflow import DEFAULT_MAX_TEXT_CHARS

# Text attachments participate in the same outbound masking as the prompt.
# Sheets only carries text. Other formats travel as file references.
_TEXT_SUFFIXES = frozenset({
    ".txt", ".text", ".md", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml",
    ".xml", ".html", ".css", ".js", ".ts", ".py", ".sh", ".log", ".toml",
})


def _verified_content(path: Path, entry: dict, remaining: int) -> tuple[str, int]:
    name = entry["name"]
    text = Path(name).suffix.lower() in _TEXT_SUFFIXES or str(entry.get("mime_type", "")).startswith("text/")
    digest = hashlib.sha256()
    prefix = bytearray()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
            # At most four bytes per UTF-8 code point. Verify the rest without retaining it.
            if text and len(prefix) < remaining * 4:
                prefix.extend(chunk[:remaining * 4 - len(prefix)])
    if size != entry["size"] or digest.hexdigest() != entry["sha256"]:
        raise ValueError
    reference = f"[添付ファイル: {name}] {path}"
    if text and remaining:
        try:
            decoded = codecs.utf_8_decode(prefix, "strict", len(prefix) == size)[0]
            if not any(ord(c) < 32 and c not in "\t\r\n\f" for c in decoded):
                if len(decoded) <= remaining and len(prefix) == size:
                    return decoded, len(decoded)
                return reference + "\n" + decoded[:remaining], remaining
        except UnicodeDecodeError:
            pass
    return reference, 0


def pickle_input_payload(attempt):
    manifests = [doc for doc in attempt.documents if doc.kind == "human_files"]
    if not manifests:
        return []
    try:
        root = agent_path("inputs", attempt.job_id).resolve(strict=True)
        payload = []
        remaining = DEFAULT_MAX_TEXT_CHARS
        for document in manifests:
            entries = json.loads(document.text)
            if not isinstance(entries, list):
                raise ValueError
            for entry in entries:
                name, size = entry["name"], entry["size"]
                if (not isinstance(name, str) or not name or name in {".", ".."}
                        or any(c in name for c in "/\\\x00") or not isinstance(size, int)
                        or size < 0):
                    raise ValueError
                path = Path(entry["path"]).resolve(strict=True)
                info = path.stat()
                if path.parent != root or not stat.S_ISREG(info.st_mode) or info.st_size != size:
                    raise ValueError
                content, used = _verified_content(path, entry, remaining)
                remaining -= used
                payload.append({"name": name, "content": content})
        return payload
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        raise RemoteAgentError(FailureClass.TOOL_DENIED, "Pickle Job attachment unavailable or changed") from exc
