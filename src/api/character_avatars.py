"""Avatar projection for the chat picker and shared character catalog."""

import asyncio
import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Awaitable, Callable

from starlette.requests import Request

from ..services.character_picker_icons import character_avatar_urls, character_portrait_urls

logger = logging.getLogger(__name__)
PRIVATE_AVATAR_HEADERS = {"Cache-Control": "private, no-store"}


async def character_avatar_owner(server: Any, request: Request) -> str:
    if getattr(server, "auth_enabled", True) is False:
        return "local"
    getter = getattr(server, "_get_user_info_from_request", None)
    if not callable(getter):
        return ""
    info = await getter(request)
    return str(info["id"]) if isinstance(info, dict) and info.get("id") else ""


def _model_pages() -> set[str]:
    """Follow the active Axum Web release, including Web-only switches after startup."""
    directory = os.getenv("AOITALK_NATIVE_STATIC_DIR")
    if not directory:
        return set()
    client = Path(directory)
    base = client.parent
    if base.parent.name == "generations" and re.fullmatch("[0-9a-f]{64}", base.name):
        store = base.parent.parent
        pointer = store / f"web-{base.name}.json"
        if pointer.is_file():
            current = json.loads(pointer.read_text(encoding="utf-8"))["current"]
            if not re.fullmatch("[0-9a-f]{64}", current):
                return set()
            if current != base.name:
                client = store / "web" / current / "client"
    pages = set()
    for page in ("front", "front3d", "front3d112", "front3d113", "front3db"):
        index = client / page / "index.html"
        marker = "home.js" if page == "front" else "model.js"
        if index.is_file() and marker in index.read_text(encoding="utf-8"):
            pages.add(page)
    return pages


def _static_model_slugs(options: list[dict], pages: set[str]) -> set[str]:
    def normalized(value: str) -> str:
        return re.sub(r"[\s_-]+", "", unicodedata.normalize("NFKC", value)).lower()

    slugs = {"kotonoha_aoi"} if "front3db" in pages else set()
    if pages & {"front", "front3d", "front3d112", "front3d113"}:
        # Same precedence and ambiguity rule as companion/voice.ts himeSlug.
        # The unfiltered manage catalog also includes disabled characters.
        enabled = [row for row in options if row.get("is_enabled") is not False]
        matches = [row for row in enabled if normalized(row["slug"]) == "meikahime"]
        if not matches:
            matches = [row for row in enabled if normalized(row.get("name") or "") == "鳴花ヒメ"]
        if len(matches) == 1:
            slugs.add(matches[0]["slug"])
    return slugs


async def attach_character_picker_data(server: Any, request: Request, characters: list[Any]) -> list[Any]:
    options = await attach_character_avatars(server, request, characters)
    rows = [row for row in options if isinstance(row, dict) and isinstance(row.get("slug"), str)]
    if not rows:
        return options
    models: set[str] = set()
    try:
        models = _static_model_slugs(rows, await asyncio.to_thread(_model_pages))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Companion page lookup skipped: %s", type(exc).__name__)
    try:
        from ..aoirig.service import model_slugs

        owner = await character_avatar_owner(server, request)
        models.update(await model_slugs(owner, [row["slug"] for row in rows]))
    except Exception as exc:
        logger.warning("Character rig lookup skipped: %s", type(exc).__name__)
    for row in rows:
        row["has_model"] = row["slug"] in models
    return options


async def attach_character_avatars(
    server: Any,
    request: Request,
    characters: list[Any],
) -> list[Any]:
    """Resolve fresh URLs for the caller. Only the resolved URLs may be exposed."""
    return await _attach(server, request, characters, "avatar_url", character_avatar_urls)


async def attach_character_portraits(
    server: Any,
    request: Request,
    characters: list[Any],
) -> list[Any]:
    """Attach the caller's full-body portrait URL. Stored paths are never exposed."""
    return await _attach(server, request, characters, "portrait_url", character_portrait_urls)


async def _attach(
    server: Any,
    request: Request,
    characters: list[Any],
    field: str,
    resolve: Callable[[str, list[str]], Awaitable[dict[str, str]]],
) -> list[Any]:
    options = [
        {key: value for key, value in character.items() if key != field}
        if isinstance(character, dict)
        else character
        for character in characters
    ]
    slugs = [
        option["slug"]
        for option in options
        if isinstance(option, dict) and isinstance(option.get("slug"), str)
    ]
    if not slugs:
        return options
    try:
        owner = await character_avatar_owner(server, request)
        if not owner:
            return options
        urls = await resolve(owner, slugs)
    except Exception as exc:
        logger.warning("Character image lookup skipped: field=%s exception_type=%s", field, type(exc).__name__)
        return options
    for option in options:
        if isinstance(option, dict) and (url := urls.get(option.get("slug"))):
            option[field] = url
    return options
