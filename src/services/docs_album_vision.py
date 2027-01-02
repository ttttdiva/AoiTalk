"""Explicit local-only vision suggestions for album thumbnails."""

from __future__ import annotations

import base64
import ipaddress
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import httpx
from openai import AsyncOpenAI

from src.llm.text_records import log_dropped, read_records
from src.services.llm_model_catalog import model_supports_vision
from src.services.media_recognition_service import MediaRecognitionService


class AlbumVisionUnavailable(Exception):
    """The configured vision route is not a supported local endpoint."""


class AlbumVisionError(Exception):
    """The thumbnail or recognition response could not be processed."""


def _local_url(raw: str) -> str:
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname
        if (
            parsed.scheme not in {"http", "https"}
            or not host
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        if host.lower() == "localhost":
            address = "127.0.0.1"
        else:
            ip = ipaddress.ip_address(host)
            if not ip.is_loopback:
                raise ValueError
            address = f"[{ip}]" if ip.version == 6 else str(ip)
        port = parsed.port
        netloc = address + (f":{port}" if port is not None else "")
        return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    except (ValueError, TypeError):
        raise AlbumVisionUnavailable("ローカル Vision の接続先が無効です") from None


def _parse_tags(text: str) -> list[str]:
    rows = read_records(text, ("タグ", "tag"), job="album_tags")
    tags: list[str] = []
    for _, value in rows:
        tag = value.strip().lstrip("#＃").strip()
        if not tag or len(tag) > 40 or any(ord(c) < 32 or ord(c) == 127 for c in tag):
            continue
        if tag not in tags:
            tags.append(tag)
        if len(tags) == 10:
            break
    log_dropped("album_tags", len(rows) - len(tags))
    if not tags:
        raise AlbumVisionError("Vision の応答からタグを読み取れません")
    return tags


async def suggest_album_tags(
    config, thumbnail: Path, *, user_id: UUID, project_id: UUID | None
) -> list[str]:
    service = MediaRecognitionService(
        config, usage_context=SimpleNamespace(user_id=user_id, project_id=project_id)
    )
    route = dict(service.vision_route())
    provider = str(route.get("provider") or "").strip().lower()
    model = str(route.get("model") or "").strip()
    if (
        provider not in {"ollama", "sglang", "openai_compatible_local"}
        or not model
        or model_supports_vision(provider, model) is False
    ):
        raise AlbumVisionUnavailable("ローカル Vision が設定されていません")
    route["provider"] = provider
    route["base_url"] = _local_url(service._route_base_url(route))
    try:
        with thumbnail.open("rb") as stream:
            image = stream.read(5 * 1024 * 1024 + 1)
        if not image or len(image) > 5 * 1024 * 1024:
            raise AlbumVisionError("サムネイルのサイズが不正です")
        data = "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30.0, connect=5.0),
        ) as http_client:
            async with AsyncOpenAI(
                base_url=route["base_url"],
                api_key="local",
                http_client=http_client,
                max_retries=0,
                timeout=30.0,
            ) as client:
                results = await service.recognize_images_with_route(
                    "画像の内容を表す短い日本語タグを最大10個、1行に1つ「タグ: 猫」の形で挙げてください。"
                    "料理や食事が主題の場合は「食事」を含めてください。",
                    [
                        {
                            "name": "thumbnail.jpg",
                            "mime_type": "image/jpeg",
                            "data": data,
                        }
                    ],
                    route,
                    client=client,
                )
        if len(results) != 1 or results[0].status != "success" or results[0].error:
            raise AlbumVisionError("画像の認識に失敗しました")
        return _parse_tags(results[0].result)
    except AlbumVisionError:
        raise
    except Exception as exc:
        raise AlbumVisionError("画像の認識に失敗しました") from exc
