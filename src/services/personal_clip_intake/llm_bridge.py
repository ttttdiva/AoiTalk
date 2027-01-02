"""クリップ取り込み用に解決されたモデルを、そのまま判定と画像認識に使う。"""

from __future__ import annotations

import base64
import logging
from contextlib import asynccontextmanager
from typing import Any, Callable

logger = logging.getLogger(__name__)


class ClipRouteIntakeModel:
    def __init__(self, config: Any, plan_llm: Callable[[str], Any]) -> None:
        self.config = config
        self.plan_llm = plan_llm
        self.client = getattr(plan_llm, "clip_ingest_client", None)
        self.route = dict(getattr(plan_llm, "clip_ingest_route", None) or {})

    @property
    def model_name(self) -> str:
        """判定を書いたモデル。次の無料モデルへ移った時は、その名前になる。"""
        answered = getattr(self.plan_llm, "answered", None) or (self.route.get("provider"), self.route.get("model"))
        return "/".join(str(part or "") for part in answered).strip("/")[:200] or "clip_ingest"

    async def complete(self, prompt: str) -> str | None:
        return str(await self.plan_llm(prompt) or "")

    def _service(self):
        from ..media_recognition_service import MediaRecognitionService

        return MediaRecognitionService(self.config, usage_context=self.client)

    async def describe_image(self, prompt: str, data: bytes, mime: str, name: str) -> tuple[str | None, str]:
        results = await self._service().recognize_images_with_route(
            prompt,
            [{"name": name or "image", "mime_type": mime,
              "data": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"}],
            self.route,
            client=self.client,
            fallback=True,
        )
        result = results[0] if results else None
        status = str(getattr(result, "status", "error") or "error")
        text = str(getattr(result, "result", "") or "") or None
        if status in {"ok", "success", "completed"} or (text and not getattr(result, "error", "")):
            return text, "ok"
        if status == "unsupported":
            return None, "unavailable"
        return text, "error"

    async def transcribe(self, data: bytes, mime: str, name: str) -> str | None:
        result = await self._service().recognize_audio(
            "この音声を日本語で文字起こししてください。",
            {"name": name or "audio", "mime_type": mime,
             "data": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"},
        )
        if getattr(result, "error", ""):
            return None
        return str(getattr(result, "result", "") or "") or None


@asynccontextmanager
async def open_intake_model(
    config: Any,
    plan_llm_factory: Callable[..., Any] | None,
    *,
    user_id: Any,
    session_id: str | None = None,
    project_id: str | None = None,
):
    """モデルが解決できない時は None を返し、ルールの判定だけで続ける。"""

    if plan_llm_factory is None:
        yield None
        return
    manager = None
    try:
        manager = plan_llm_factory(user_id=str(user_id), session_id=session_id, project_id=project_id)
        plan_llm = await manager.__aenter__()
    except Exception:  # noqa: BLE001
        logger.warning("clip intake model is unavailable; using rules only", exc_info=True)
        yield None
        return
    try:
        yield ClipRouteIntakeModel(config, plan_llm)
    finally:
        try:
            await manager.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            logger.warning("clip intake model cleanup failed", exc_info=True)
