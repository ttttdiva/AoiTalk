"""Files the owner attached to a message of the desk.

The message keeps one line per file with its place on this PC, so every model, card and later turn reads the
same words. An image also goes to a model that can see it.
"""
from __future__ import annotations

import base64
from collections.abc import Iterator, Sequence
from pathlib import Path
import re
import shutil
from typing import Any

from . import chat_attachment_limits as limits

_LINES = re.compile(r"(?:\n\n|\A)(?:\[添付ファイル: [^\n]*\] [^\n]*(?:\n|\Z))+\Z")
_IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
_HEADS = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))
_TEXTS = {".txt", ".md", ".csv", ".tsv", ".json", ".log", ".yaml", ".yml", ".xml", ".html", ".py", ".js", ".ts", ".tsx", ".css",
          ".sql", ".ps1", ".sh", ".toml", ".ini", ".cfg", ".conf", ".ttl"}


def _image(path: Path) -> str | None:
    if path.suffix.lower() not in _IMAGES:
        return None
    with path.open("rb") as source:
        head = source.read(16)
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return next((mime for start, mime in _HEADS if head.startswith(start)), None)


def checked(root: str | Path, owner: str, files: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The owner's own uploads, with the facts of the files themselves. LookupError: one of them is not there."""
    prefix = f"_users/user_{owner}/attachments/"
    base = (Path(root) / prefix).resolve()
    found = []
    for item in files:
        relative = str(item.get("path") or "").replace("\\", "/")
        path = (Path(root) / relative).resolve()
        if not relative.startswith(prefix) or path.parent != base or not path.is_file():
            raise LookupError(str(item.get("name") or relative))
        found.append({"name": path.name, "path": relative, "size": path.stat().st_size, "place": str(path),
                      **({"mime_type": mime} if (mime := _image(path)) else {})})
    return found


def told(text: str, files: Sequence[dict[str, Any]]) -> str:
    lines = "\n".join(f"[添付ファイル: {item['name']}] {item['place']}" for item in files)
    return "\n\n".join(part for part in (text.rstrip() if lines else text, lines) if part)


def words(content: str) -> str:
    """What the owner typed, without the lines of the files."""
    return _LINES.sub("", content)


def named(content: str) -> list[dict[str, Any]]:
    """The files whose lines a card copied from the owner's message."""
    found = []
    for name, place in re.findall(r"^\[添付ファイル: ([^\n]*?)\] ([^\n]+)$", content, re.M):
        path = Path(place.strip())
        if path.parent.name == "attachments" and path.is_file():
            found.append({"name": name, "place": str(path), "size": path.stat().st_size,
                          **({"mime_type": mime} if (mime := _image(path)) else {})})
    return found


def images(files: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in files if item.get("mime_type") and item.get("size", 0) <= limits.MAX_CHAT_ATTACHMENT_BYTES]


def inline_images(files: Sequence[dict[str, Any]]) -> Iterator[dict[str, str]]:
    for item in images(files):
        data = limits.read_inline_media(Path(item["place"]))
        if data:
            yield {"name": item.get("name") or Path(item["place"]).name, "mimeType": item["mime_type"],
                   "data": f"data:{item['mime_type']};base64," + base64.b64encode(data).decode()}


def sees(route: dict[str, Any]) -> bool:
    """Whether this route of the desk takes an image itself."""
    from src.jobs.executors.api_llm import route_supports_images
    from src.jobs.harness_routes import executor_id_for_provider
    from src.jobs.types import RouteEntry

    provider, model = str(route.get("provider") or ""), str(route.get("model") or "")
    executor = route.get("executor") or executor_id_for_provider(provider)
    # edition:personal begin personal-ai
    if executor == "gemini_web":
        return True
    # edition:personal end personal-ai
    return (executor in ("codex", "claude_code", "antigravity") or executor == "pool" and model.startswith("gemini-")
            or route_supports_images(RouteEntry(executor, provider, model)))


async def seeing_first(routes: Any) -> Any:
    """The same order, with the routes that cannot see an image after all that can."""
    blind = []
    async for route in routes:
        if sees(route):
            yield route
        else:
            blind.append(route)
    for route in blind:
        yield route


async def described(config: Any, text: str, files: Sequence[dict[str, Any]]) -> str:
    """The images in words, for a model that cannot see them."""
    from src.assistant.chat_attachment_utils import format_media_recognition_block
    from src.services.media_recognition_service import MediaRecognitionService

    service = MediaRecognitionService(config)
    blocks = []
    for image in inline_images(files):
        blocks.extend(format_media_recognition_block(result) for result in await service.recognize_images(text, [image]))
    return "\n\n".join(blocks)


def documents(files: Sequence[dict[str, Any]]) -> tuple:
    """For a web app, which opens no folder of this PC: images as uploads, text files as their text."""
    from src.jobs.types import ContextDocument
    from .document_workflow import DEFAULT_MAX_TEXT_CHARS

    found = []
    remaining = DEFAULT_MAX_TEXT_CHARS
    for item in files:
        path = Path(item["place"])
        if item.get("mime_type"):
            found.append(ContextDocument("human_image", item["name"], item["mime_type"], item["place"]))
        elif path.suffix.lower() in _TEXTS and remaining:
            with path.open(encoding="utf-8", errors="replace") as source:
                text = source.read(remaining)
            found.append(ContextDocument("human_files", item["name"], text, item["place"]))
            remaining -= len(text)
    return tuple(found)


def beside(folder: str | Path, text: str, files: Sequence[dict[str, Any]]) -> str:
    """A CLI reads its own folder, so the files stand there too. Returns the words with these places."""
    for item in files:
        copy = Path(folder) / "attachments" / item["name"]
        copy.parent.mkdir(exist_ok=True)
        if not copy.exists() or copy.stat().st_size != item["size"]:
            shutil.copyfile(item["place"], copy)
        text = text.replace(item["place"], str(copy))
    return text
