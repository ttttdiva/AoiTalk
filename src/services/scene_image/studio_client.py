"""シーン画像を 73 Generation Studio（NovelAI V5 Full）で生成する。

41 はプロンプトと seed を渡し、完成画像を受け取るだけで、画像モデルもトークンも持たない。
認証は ``generation_studio_auth`` の短命アクセストークンを使う。
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from ...features import Features
from ..generation_studio_auth import (
    GenerationStudioUnavailableError,
    generation_studio_token_provider,
)
from ..outbound_privacy_service import (
    EgressDescriptor,
    OutboundPrivacyGateway,
    PrivacyError,
)
from .studio_launcher import ensure_studio_running

logger = logging.getLogger(__name__)

ORIGIN_ENV = "AOITALK_SCENE_IMAGE_STUDIO_ORIGIN"
_ORIGIN_FALLBACK_ENV = "AOITALK_GENERATION_STUDIO_ASSET_ORIGIN"
PROJECT_ENV = "AOITALK_SCENE_IMAGE_STUDIO_PROJECT_ID"
# 73 の catalog にある "NovelAI V5 Full" の固定 selection id。V4.5 へは切り替えない。
MODEL_SELECTION_ID = "ims_5b0e8aabe8517f8c29c370c1980b57d8"
MODEL_ID = "nai-diffusion-5-full"
SIZE_PRESET_ID = "normal_portrait"

_DEFAULT_TIMEOUT_SECONDS = 180.0
_POLL_INTERVAL_SECONDS = 1.5
_MAX_POLL_ERRORS = 5
_MAX_IMAGE_BYTES = 32 * 1024 * 1024
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
# NovelAI は同じアカウントの同時生成を1件しか受けない。73 や直接呼び出しの別の生成と
# 重なった拒否は何も生成していないため、間隔を空けて別の依頼として送り直す。
_RATE_LIMITED = "generation_failed:provider_rate_limited"
_RATE_LIMIT_DELAYS = (5.0, 8.0, 12.0, 15.0)
_RATE_LIMIT_WAIT_SECONDS = 600.0
_FAILED_STATUSES = frozenset({"failed", "cancelled", "quarantined"})
_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
)


class SceneImageStudioError(RuntimeError):
    """73 で生成できない。``str(exc)`` は秘密を含まない固定の理由コード。"""


@dataclass(frozen=True)
class StudioImage:
    data: bytes
    mime_type: str
    extension: str
    run_id: str
    asset_id: str


def studio_origin() -> str | None:
    """設定された 73 の origin（path などを持たない http/https）。"""
    raw = (os.getenv(ORIGIN_ENV) or os.getenv(_ORIGIN_FALLBACK_ENV) or "").strip().rstrip("/")
    if not raw:
        return None
    parts = urlsplit(raw)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.path
        or parts.query
        or parts.fragment
    ):
        logger.warning("%s が origin 形式ではないためシーン画像生成を使えません", ORIGIN_ENV)
        return None
    return raw


def is_scene_image_studio_available() -> bool:
    return bool(
        not Features.is_enterprise()
        and studio_origin()
        and generation_studio_token_provider().configured
    )


class _Studio:
    def __init__(self, client: Any, origin: str) -> None:
        self.client = client
        self.origin = origin
        self.project_id = (os.getenv(PROJECT_ENV) or "").strip() or None
        self.provider = generation_studio_token_provider()

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            async for token in self.provider.attempts(self.origin, self.project_id):
                response = await self.client.request(
                    method,
                    f"{self.origin}{path}",
                    headers={"Authorization": f"Bearer {token}"},
                    **kwargs,
                )
                if response.status_code != 401:
                    return response
        except GenerationStudioUnavailableError as exc:
            raise SceneImageStudioError(exc.code) from None
        raise SceneImageStudioError("studio_auth_failed")

    async def cancel(self, run_id: str) -> None:
        try:
            await self.request("POST", f"/api/v1/jobs/{run_id}/cancel")
        except (httpx.HTTPError, SceneImageStudioError):
            logger.warning("73 の生成取消に失敗しました (run=%s)", run_id)


def _body(response: Any, stage: str) -> Mapping[str, Any]:
    try:
        body = response.json()
    except ValueError:
        body = None
    if not 200 <= response.status_code < 300:
        code = ""
        if isinstance(body, Mapping):
            error = body.get("error")
            source = error if isinstance(error, Mapping) else body
            code = str(source.get("code") or "")
        detail = f":{code}" if _CODE_RE.fullmatch(code) else ""
        raise SceneImageStudioError(f"{stage}_http_{response.status_code}{detail}")
    if not isinstance(body, Mapping):
        raise SceneImageStudioError(f"{stage}_invalid_response")
    return body


def _opaque_id(value: Any, stage: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise SceneImageStudioError(f"{stage}_invalid_response")
    return value


async def _wait_for_asset(
    studio: _Studio, run_id: str, *, deadline: float, poll_interval: float
) -> str:
    errors = 0
    while True:
        try:
            response = await studio.request("GET", f"/api/v1/jobs/{run_id}")
            job = _body(response, "job")
            errors = 0
        except (httpx.HTTPError, SceneImageStudioError) as exc:
            errors += 1
            if errors >= _MAX_POLL_ERRORS:
                raise SceneImageStudioError("job_unreachable") from exc
            job = {}
        status = str(job.get("status") or "")
        if status == "succeeded":
            assets = job.get("output_asset_ids")
            if not isinstance(assets, list) or not assets:
                raise SceneImageStudioError("job_without_output")
            return _opaque_id(assets[0], "job")
        if status in _FAILED_STATUSES:
            code = str(job.get("error_code") or "")
            detail = f":{code}" if _CODE_RE.fullmatch(code) else ""
            raise SceneImageStudioError(f"generation_{status}{detail}")
        if time.monotonic() >= deadline:
            raise SceneImageStudioError("generation_timeout")
        await asyncio.sleep(poll_interval)


async def _download(studio: _Studio, asset_id: str) -> tuple[bytes, str, str]:
    response = await studio.request("GET", f"/api/v1/assets/{asset_id}/content")
    if response.status_code != 200:
        raise SceneImageStudioError(f"asset_http_{response.status_code}")
    data = response.content
    if len(data) > _MAX_IMAGE_BYTES:
        raise SceneImageStudioError("asset_too_large")
    for signature, mime_type, extension in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return data, mime_type, extension
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "image/webp", ".webp"
    raise SceneImageStudioError("asset_not_an_image")


async def generate_scene_image(
    prompt: str,
    negative_prompt: str,
    *,
    seed: int,
    idempotency_key: str,
    gateway: OutboundPrivacyGateway,
    client_factory: Callable[[], Any] | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    poll_interval: float = _POLL_INTERVAL_SECONDS,
    rate_limit_wait: float = _RATE_LIMIT_WAIT_SECONDS,
) -> StudioImage:
    """73 へ1枚の生成を依頼し、完成した画像を返す。

    73 が停止していれば起動してから送り直し、NovelAI が同時生成で拒否した場合は
    ``rate_limit_wait`` 秒まで再送する。``timeout`` は依頼1回ごとの完成待ち。
    """
    origin = studio_origin()
    if origin is None or not is_scene_image_studio_available():
        raise SceneImageStudioError("studio_unconfigured")
    start_attempted = False
    retries = 0
    rate_limit_deadline: float | None = None
    while True:
        try:
            return await _generate_once(
                origin,
                prompt,
                negative_prompt,
                seed=seed,
                # 接続できずに送り直す場合は同じキーのまま（73 が二重生成を防ぐ）。
                idempotency_key=(
                    f"{idempotency_key}:retry{retries}" if retries else idempotency_key
                ),
                gateway=gateway,
                client_factory=client_factory,
                timeout=timeout,
                poll_interval=poll_interval,
            )
        except SceneImageStudioError as exc:
            reason = str(exc)
            if reason == "studio_unavailable" and not start_attempted:
                start_attempted = True
                if await ensure_studio_running(origin):
                    continue
            if reason != _RATE_LIMITED:
                raise
            if rate_limit_deadline is None:
                rate_limit_deadline = time.monotonic() + rate_limit_wait
            delay = _RATE_LIMIT_DELAYS[min(retries, len(_RATE_LIMIT_DELAYS) - 1)]
            delay *= random.uniform(0.8, 1.2)
            if time.monotonic() + delay > rate_limit_deadline:
                raise
            retries += 1
            logger.info("NovelAI が混雑しているため %.0f 秒後に再送します (%d回目)", delay, retries)
            await asyncio.sleep(delay)


async def _generate_once(
    origin: str,
    prompt: str,
    negative_prompt: str,
    *,
    seed: int,
    idempotency_key: str,
    gateway: OutboundPrivacyGateway,
    client_factory: Callable[[], Any] | None,
    timeout: float,
    poll_interval: float,
) -> StudioImage:
    factory = client_factory or (
        lambda: httpx.AsyncClient(timeout=30.0, follow_redirects=False, trust_env=False)
    )
    submit_path = "/api/v1/image-generations"
    deadline = time.monotonic() + timeout
    try:
        async with factory() as client:
            studio = _Studio(client, origin)

            async def send(payload: Any) -> Mapping[str, Any]:
                if not isinstance(payload, Mapping):
                    raise PrivacyError("scene image egress payload is malformed")
                response = await studio.request(
                    "POST",
                    submit_path,
                    json={
                        "prompt": str(payload.get("prompt") or ""),
                        "negative_prompt": str(payload.get("negative_prompt") or ""),
                        "image_model_selection_id": MODEL_SELECTION_ID,
                        "size_preset_id": SIZE_PRESET_ID,
                        "seed": seed,
                        "idempotency_key": idempotency_key,
                    },
                )
                return _body(response, "submit")

            destination = f"{origin}{submit_path}"
            # 宛先が loopback でも 73 は NovelAI へ送るため、外部送信として扱う。
            submitted = await gateway.execute(
                {"prompt": prompt, "negative_prompt": negative_prompt},
                provider="novelai",
                descriptor=EgressDescriptor(
                    action="scene_image.generate",
                    transport="httpx.AsyncClient.request",
                    destination=destination,
                    provider="novelai",
                    tool="scene_image",
                    model=MODEL_ID,
                ),
                sender=send,
                base_url=destination,
                source_kind="scene_image",
            )
            run_id = _opaque_id(submitted.get("run_id"), "submit")
            try:
                asset_id = await _wait_for_asset(
                    studio, run_id, deadline=deadline, poll_interval=poll_interval
                )
            except (asyncio.CancelledError, SceneImageStudioError) as exc:
                # 73 側で実行が残り得る打ち切りだけ、取消を依頼する。
                if isinstance(exc, asyncio.CancelledError) or str(exc) in {
                    "generation_timeout",
                    "job_unreachable",
                }:
                    await studio.cancel(run_id)
                raise
            data, mime_type, extension = await _download(studio, asset_id)
    except httpx.HTTPError as exc:
        raise SceneImageStudioError("studio_unavailable") from exc
    return StudioImage(data, mime_type, extension, run_id, asset_id)
