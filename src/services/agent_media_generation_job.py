"""Image / video generation asked for by an agent.

AoiDots calls the ``generate_media`` tool. GPT dots is tried first for eligible images, then the local, free
ComfyUI adapter; the produced file is stored as generated media.

Three outcomes are kept apart, because they mean different things to the
people reading the card:

* ``produced``       -- a file exists; quality is judged later by an
                        independent review (a rejection is recorded there as
                        ``artifact_rejected``, never as a generation failure);
* ``result_unknown`` -- the adapter accepted (or may have accepted) the
                        request but never answered with a terminal state.  The
                        request is not resubmitted automatically: it may still
                        produce output;
* ``failed``         -- the adapter answered with a failure, or was not
                        reachable before anything was submitted.

A produced file is also checked for being (nearly) blank.  That is recorded in
``quality_flags`` (``blank_image``) while the outcome stays ``produced``, and the
result text carries the prompt, the image size and the luminance statistics, so
a reviewer who cannot look at the picture still has facts to judge by.

The adapter is pluggable so tests (and future providers such as Generation
Studio) can supply their own; no paid API or OpenRouter route is used here.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import io
import json
import logging
import mimetypes
import re
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from src.jobs.types import (ArtifactRef, AttemptHandle, AttemptInput, AttemptProgress, AttemptResult,
                            ExecutorCapabilities, FailureClass, RouteEntry, SideEffects,
                            StepKind, Usage)

logger = logging.getLogger(__name__)

EXECUTOR_ID = "agent_media_generation"
MEDIA_KINDS = ("image", "video")

OUTCOME_PRODUCED = "produced"
OUTCOME_RESULT_UNKNOWN = "result_unknown"
OUTCOME_FAILED = "failed"

_MAX_PROMPT_CHARS = 4000
_MAX_FRAMES = 32
_DEFAULT_VIDEO_FRAMES = 8
_DEFAULT_VIDEO_FPS = 4.0
_MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                ".gif": "image/gif", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}
_PROMPT_PLACEHOLDER = "{{prompt}}"
_NEGATIVE_PLACEHOLDER = "{{negative_prompt}}"
#: A prompt whose characters are mostly non-ASCII (Japanese) is refused: the
#: default workflow's checkpoint is an English-tag SDXL model, and a Japanese
#: prompt produced a flat gray image and an unrelated sketch in production.
_NON_ENGLISH_RATIO_LIMIT = 0.3
PROMPT_NOT_ENGLISH_MESSAGE = (
    "prompt_not_english: prompt（または negative_prompt）が日本語など非英語の文字主体です。"
    "画像・動画の生成モデルは英語のプロンプトで最も安定して動きます。被写体・構図・画風・色調を具体的に書いた"
    "英語の prompt に書き直して、もう一度 generate_media を呼んでください（negative_prompt も英語で指定できます）。"
    " / The prompt is mostly non-English. Rewrite it in English, concretely describing the subject, "
    "composition, art style and color tone, then call generate_media again."
)
#: Luminance standard deviation (0-255) below which an image counts as blank.
BLANK_IMAGE_LUMA_STDDEV = 4.0
QUALITY_BLANK_IMAGE = "blank_image"
QUALITY_UNREADABLE_IMAGE = "unreadable_image"
#: A video made by the built-in fallback (``comfyui.video_workflow`` unset): independent frames, no temporal continuity.
#: Not a defect by itself (the independent review decides), but never reported as a motion model's video.
QUALITY_FRAMES_INDEPENDENT = "frames_independent"
FRAME_BATCH_METHOD = "frame_batch_animated_webp"
VIDEO_WORKFLOW_HINT = (
    "comfyui.video_workflow（設定 API の comfyui.video_workflow）に、登録済みの動画 workflow の名前（API 形式 JSON・{{prompt}} 入り）か"
    "絶対パスを設定すると、フレーム間が連続した動画を生成します。未設定のままでは、独立した画像を並べたフレーム列です。"
)
REVIEW_GUIDANCE = (
    "別に示す「画像・動画の認識結果」（認識モデルが成果物の実体を見た結果）があるときは、画素の内容はそれで判定する。"
    "認識結果が無く、画像そのものを直接確認できない場合は、その旨を明記し、寸法・ファイルサイズ・輝度統計・使用プロンプト・"
    "品質フラグなど確認可能な項目だけで判定する。見ていない構図・被写体・画風を推測で合格にしない。"
    "blank_image（ほぼ無地）は生成不良として扱い、不合格にする。"
)


@dataclass(frozen=True)
class MediaGenerationRequest:
    kind: str
    prompt: str
    negative_prompt: str = ""
    workflow_name: str | None = None
    width: int | None = None
    height: int | None = None
    frames: int | None = None
    fps: float | None = None
    seed: int | None = None
    nsfw: bool = False


@dataclass(frozen=True)
class GeneratedFile:
    data: bytes
    filename: str
    mime_type: str


@dataclass(frozen=True)
class MediaGenerationOutcome:
    status: str  # produced | result_unknown | failed
    files: Sequence[GeneratedFile] = ()
    error_code: str | None = None
    detail: str | None = None
    external_ref: str | None = None
    #: The adapter was reachable and the request may have left this process.
    submitted: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)


class MediaGenerationAdapter(Protocol):
    name: str

    async def generate(self, request: MediaGenerationRequest) -> MediaGenerationOutcome: ...


def is_mostly_non_english(text: str) -> bool:
    """Whether most non-space characters are outside ASCII (Japanese, for example)."""
    characters = [character for character in str(text or "") if not character.isspace()]
    if not characters:
        return False
    return sum(1 for character in characters if ord(character) > 127) / len(characters) > _NON_ENGLISH_RATIO_LIMIT


def analyze_image(data: bytes) -> dict[str, Any] | None:
    """Size and luminance statistics of an image file, or ``None`` when it cannot be decoded."""
    try:
        from PIL import Image, ImageStat

        with Image.open(io.BytesIO(data)) as image:
            image.load()  # the first frame of an animated file
            width, height = image.size
            gray = image.convert("L")
        stat = ImageStat.Stat(gray)
        low, high = gray.getextrema()
        return {"width": int(width), "height": int(height), "luma_mean": round(float(stat.mean[0]), 1),
                "luma_stddev": round(float(stat.stddev[0]), 2), "luma_min": int(low), "luma_max": int(high)}
    except Exception:  # noqa: BLE001 - an undecodable file is reported as a quality flag, not an error
        return None


def quality_flags_for(kind: str, info: Mapping[str, Any] | None) -> list[str]:
    """Quality flags of one produced file; the Job outcome stays ``produced``."""
    if info is None:
        return [QUALITY_UNREADABLE_IMAGE] if kind == "image" else []
    return [QUALITY_BLANK_IMAGE] if float(info["luma_stddev"]) < BLANK_IMAGE_LUMA_STDDEV else []


def review_text(request: MediaGenerationRequest, files: Sequence[Mapping[str, Any]], flags: Sequence[str]) -> str:
    """Result text for the Job dossier: what a reviewer needs to judge without seeing the file."""
    lines = [f"{request.kind}を{len(files)}件生成しました。", f"使用プロンプト: {request.prompt[:500]}"]
    if request.negative_prompt:
        lines.append(f"ネガティブプロンプト: {request.negative_prompt[:200]}")
    for number, item in enumerate(files, 1):
        parts = [f"{item.get('byte_size', 0)}バイト"]
        if item.get("width"):
            parts.insert(0, f"{item['width']}x{item['height']}px")
            parts.append(f"輝度平均{item['luma_mean']}・標準偏差{item['luma_stddev']}")
        else:
            parts.append("画像として読み取れない/統計なし")
        lines.append(f"ファイル{number}: " + " / ".join(parts))
    if flags:
        lines.append("品質フラグ: " + ", ".join(flags)
                     + "（blank_image=ほぼ無地。生成不良の疑い。unreadable_image=画像として開けない。"
                       "frames_independent=動画 workflow が未設定のため独立フレームの並び。フレーム間の連続性は保証されない）")
    if QUALITY_FRAMES_INDEPENDENT in flags:
        lines.append("動画の生成方法: " + VIDEO_WORKFLOW_HINT)
    lines.append("レビュー方法: " + REVIEW_GUIDANCE)
    return "\n".join(lines)


def request_from_options(options: Mapping[str, Any]) -> MediaGenerationRequest:
    """Validate the persisted step options into a generation request."""
    kind = str(options.get("kind") or "")
    if kind not in MEDIA_KINDS:
        raise ValueError("kind must be image or video")
    prompt = str(options.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt is required")
    if is_mostly_non_english(prompt) or is_mostly_non_english(str(options.get("negative_prompt") or "")):
        raise ValueError(PROMPT_NOT_ENGLISH_MESSAGE)

    def number(name: str, cast: Any, low: float, high: float) -> Any:
        value = options.get(name)
        if value is None:
            return None
        value = cast(value)
        if not low <= value <= high:
            raise ValueError(f"{name} is out of range")
        return value

    workflow = options.get("workflow_name")
    return MediaGenerationRequest(
        kind=kind, prompt=prompt[:_MAX_PROMPT_CHARS],
        negative_prompt=str(options.get("negative_prompt") or "")[:_MAX_PROMPT_CHARS],
        workflow_name=str(workflow) if workflow else None,
        width=number("width", int, 64, 4096), height=number("height", int, 64, 4096),
        frames=number("frames", int, 2, _MAX_FRAMES), fps=number("fps", float, 0.5, 60.0),
        seed=number("seed", int, 0, 2**32 - 1),
        nsfw=options.get("nsfw", False) is not False or bool(options.get("specialty_team")),
    )


# --------------------------------------------------------------------------- #
# ComfyUI adapter (local, free)
# --------------------------------------------------------------------------- #


def _substitute(value: Any, prompt: str, negative: str) -> Any:
    if isinstance(value, str):
        return value.replace(_PROMPT_PLACEHOLDER, prompt).replace(_NEGATIVE_PLACEHOLDER, negative)
    if isinstance(value, list):
        return [_substitute(item, prompt, negative) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, prompt, negative) for key, item in value.items()}
    return value


def _is_api_prompt(workflow: Any) -> bool:
    return (isinstance(workflow, dict) and bool(workflow) and "nodes" not in workflow
            and all(isinstance(node, dict) and "class_type" in node for node in workflow.values()))


def animate_frame_batch(prompt: dict[str, Any], *, frames: int, fps: float) -> dict[str, Any]:
    """Turn a txt2img API prompt into a short animated WEBP of ``frames`` frames.

    This is the built-in fallback when no motion-model workflow is
    registered.  Frames are sampled as one latent batch, so the result is a
    real animated file but not temporally coherent; the independent review
    decides whether it is acceptable.
    """
    animated = copy.deepcopy(prompt)
    latents = [node for node in animated.values() if node.get("class_type") == "EmptyLatentImage"]
    savers = [key for key, node in animated.items() if node.get("class_type") == "SaveImage"]
    if len(latents) != 1 or len(savers) != 1:
        raise ValueError("default workflow cannot be animated")
    latents[0].setdefault("inputs", {})["batch_size"] = frames
    images = animated[savers[0]].get("inputs", {}).get("images")
    animated[savers[0]] = {"class_type": "SaveAnimatedWEBP", "inputs": {
        "images": images, "filename_prefix": "aoitalk_video", "fps": float(fps),
        "lossless": False, "quality": 85, "method": "default"}}
    return animated


class ComfyUIMediaAdapter:
    """Generate through the configured local ComfyUI server.

    * image: the configured default txt2img workflow (or ``workflow_name``);
    * video: ``workflow_name`` / ``comfyui.video_workflow`` when registered
      (API-format JSON with ``{{prompt}}`` placeholders, any of the
      ``images`` / ``gifs`` / ``videos`` output keys), otherwise the
      built-in animated frame batch.
    """

    name = "comfyui"

    def __init__(self, config: Any = None, service: Any = None, *, timeout_seconds: float | None = None):
        self.config = config
        self._service = service
        self.timeout_seconds = timeout_seconds

    def _comfy(self) -> Any:
        if self._service is None:
            from .comfyui_service import get_comfyui_service
            self._service = get_comfyui_service(self.config)
        return self._service

    def _setting(self, key: str) -> Any:
        config = self.config
        if config is None:
            return None
        try:
            section = config.get("comfyui", {}) if hasattr(config, "get") else {}
        except Exception:
            return None
        return section.get(key) if isinstance(section, Mapping) else None

    async def _workflow(self, service: Any, request: MediaGenerationRequest) -> tuple[dict[str, Any], str]:
        overrides: dict[str, Any] = {key: value for key, value in (
            ("width", request.width), ("height", request.height), ("seed", request.seed)) if value is not None}
        configured = self._setting("video_workflow") if request.kind == "video" and not request.workflow_name else None
        name = request.workflow_name or configured
        if name:
            # A requested name must be a registered workflow; only the operator
            # setting may point at a file elsewhere.
            path = Path(str(name))
            if not (configured and path.is_absolute() and path.is_file()):
                path = service._workflow_target(str(name), require_existing=True)
            workflow = service._load_workflow(str(path))
            if _is_api_prompt(workflow):
                return _substitute(workflow, request.prompt, request.negative_prompt), "registered_workflow"
            return service._workflow_to_api_prompt(workflow, request.prompt, request.negative_prompt, overrides), "registered_workflow"
        default_path = getattr(service, "default_workflow_path", None)
        if not default_path or not Path(str(default_path)).exists():
            default_path = await service.ensure_default_workflow(overrides)
        if request.kind == "video":
            overrides.setdefault("width", 768)
            overrides.setdefault("height", 768)
        workflow = service._load_workflow(str(default_path))
        checkpoint = await self._available_checkpoint(service, workflow)
        if checkpoint:
            overrides["checkpoint"] = checkpoint
        prompt = service._workflow_to_api_prompt(workflow, request.prompt, request.negative_prompt, overrides)
        if request.kind == "image":
            return prompt, "default_workflow"
        return animate_frame_batch(prompt, frames=request.frames or _DEFAULT_VIDEO_FRAMES,
                                   fps=request.fps or _DEFAULT_VIDEO_FPS), FRAME_BATCH_METHOD

    @staticmethod
    async def _available_checkpoint(service: Any, workflow: Mapping[str, Any]) -> str | None:
        """Map the default workflow's checkpoint to a name the server lists.

        ComfyUI lists checkpoints with their sub-folder (``anime/x.safetensors``);
        a workflow saved with the bare file name would be rejected.
        """
        wanted = next((str((node.get("widgets_values") or [""])[0]) for node in workflow.get("nodes", [])
                       if node.get("type") == "CheckpointLoaderSimple"), "")
        try:
            info = await service.object_info("CheckpointLoaderSimple")
            choices = [str(item) for item in info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]]
        except Exception:  # noqa: BLE001 - keep the workflow value; the server answers for it
            return None
        if not choices or wanted in choices:
            return None

        def base(name: str) -> str:
            return name.replace("\\", "/").rsplit("/", 1)[-1]

        return next((item for item in choices if base(item) == base(wanted)), None) or choices[0]

    @staticmethod
    async def _workflow_name_help(service: Any, name: str, reason: str) -> str:
        """The failure text for an unusable ``workflow_name``: which names can be used (or none needed)."""
        try:
            names = [str(item["name"]) for item in await service.list_workflows()]
        except Exception:  # noqa: BLE001 - the hint is best effort
            names = []
        available = ("利用できる workflow 名: " + ", ".join(names[:20])) if names else "登録済みの workflow はありません"
        return (f"workflow_name「{name}」は使えません（{reason}）。{available}。"
                "workflow_name の指定は不要です（省略するとデフォルトの workflow を使います）。")

    async def generate(self, request: MediaGenerationRequest) -> MediaGenerationOutcome:
        from .comfyui_service import ComfyUIError

        service = self._comfy()
        if not getattr(service, "enabled", True):
            return MediaGenerationOutcome(OUTCOME_FAILED, error_code="adapter_disabled",
                                          detail="ComfyUI連携は無効です")
        if not await service.is_available():
            return MediaGenerationOutcome(OUTCOME_FAILED, error_code="adapter_unavailable",
                                          detail="ComfyUIに接続できません")
        try:
            prompt, method = await self._workflow(service, request)
        except (ValueError, OSError, KeyError, TypeError, ComfyUIError) as exc:
            detail = str(exc)[:300]
            if request.workflow_name:
                detail = await self._workflow_name_help(service, request.workflow_name, detail)
            return MediaGenerationOutcome(OUTCOME_FAILED, error_code="workflow_invalid", detail=detail)
        metadata = {"adapter": self.name, "method": method}
        try:
            prompt_id = await service.submit_prompt(prompt)
        except ComfyUIError as exc:
            text = str(exc)
            # Validation errors are answered by the server; a transport error
            # leaves it unknown whether the request was queued.
            if "通信失敗" in text or "timeout" in text.lower():
                return MediaGenerationOutcome(OUTCOME_RESULT_UNKNOWN, error_code="adapter_response_unknown",
                                              detail=text[:300], submitted=True, metadata=metadata)
            return MediaGenerationOutcome(OUTCOME_FAILED, error_code="adapter_rejected", detail=text[:300],
                                          submitted=True, metadata=metadata)
        try:
            recovered = await service.wait_for_terminal(prompt_id, timeout_seconds=self.timeout_seconds)
        except ComfyUIError as exc:
            return MediaGenerationOutcome(OUTCOME_RESULT_UNKNOWN, error_code="adapter_response_unknown",
                                          detail=str(exc)[:300], external_ref=prompt_id, submitted=True,
                                          metadata=metadata)
        if recovered.get("state") != "completed":
            status = (recovered.get("evidence") or {}).get("status") or {}
            return MediaGenerationOutcome(OUTCOME_FAILED, error_code="generation_failed",
                                          detail=json.dumps(status.get("messages") or [], ensure_ascii=False, default=str)[:300],
                                          external_ref=prompt_id, submitted=True, metadata=metadata)
        locators = service.output_locators(recovered.get("history") or {},
                                           keys=("images", "gifs", "videos") if request.kind == "video" else ("images",))
        if not locators:
            return MediaGenerationOutcome(OUTCOME_FAILED, error_code="generation_output_missing",
                                          detail="生成結果にファイルがありません", external_ref=prompt_id,
                                          submitted=True, metadata=metadata)
        files = []
        try:
            for locator in locators[:4]:
                data = await service.view_bytes(locator, allow_video=request.kind == "video")
                mime = (_MEDIA_TYPES.get(Path(locator["filename"]).suffix.lower())
                        or mimetypes.guess_type(locator["filename"])[0] or "application/octet-stream")
                files.append(GeneratedFile(data, locator["filename"], mime))
        except ComfyUIError as exc:
            # The server reported completion but the file could not be read.
            return MediaGenerationOutcome(OUTCOME_RESULT_UNKNOWN, error_code="output_download_unknown",
                                          detail=str(exc)[:300], external_ref=prompt_id, submitted=True,
                                          metadata=metadata)
        return MediaGenerationOutcome(OUTCOME_PRODUCED, files=tuple(files), external_ref=prompt_id,
                                      submitted=True, metadata=metadata)


#: GPT dots の画像を待つ上限と、ローカルの生成のために残す時間（秒）。
DOTS_IMAGE_WAIT_SECONDS = 40 * 60
LOCAL_FALLBACK_RESERVE_SECONDS = 15 * 60

_ADULT_PROMPT = re.compile(r"\b(?:nsfw|adult[ _-]only|explicit|erotic|nude|nudity|naked|porn(?:ographic)?|hentai|sex(?:ual|ually)?)\b|成人向け|性的|裸体", re.IGNORECASE)


def _prefer_dots(request: MediaGenerationRequest) -> bool:
    # Preserve explicit local workflows/seeds rather than sending unsupported reproducibility controls.
    return (request.kind == "image" and not request.nsfw and not request.workflow_name and request.seed is None
            and not _ADULT_PROMPT.search(request.prompt))


def default_adapter(config: Any) -> MediaGenerationAdapter:
    return ComfyUIMediaAdapter(config)


# --------------------------------------------------------------------------- #
# Executor
# --------------------------------------------------------------------------- #


def _staging_dir(job_id: str) -> Path:
    from src.services.agent_storage import agent_roots
    return agent_roots("jobs")[0] / job_id / "media"


class AgentMediaGenerationExecutor:
    id = EXECUTOR_ID

    def __init__(self, context: Any, adapter: MediaGenerationAdapter | None = None):
        self.context = context
        self.adapter = adapter
        self._attempts: dict[str, AttemptInput] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancelled: set[str] = set()

    def capabilities(self, route: RouteEntry) -> ExecutorCapabilities:
        return ExecutorCapabilities("none", False, False, False, False, self.id, "local")

    async def start(self, attempt: AttemptInput) -> AttemptHandle:
        self._attempts[attempt.attempt_id] = attempt
        return AttemptHandle(attempt.attempt_id, self.id, {})

    async def resume(self, handle: AttemptHandle, attempt: AttemptInput, *, on_progress: Any) -> AttemptResult:
        raise NotImplementedError

    async def cancel(self, handle: AttemptHandle) -> None:
        task = self._tasks.get(handle.attempt_id)
        if task:
            task.cancel()
        else:
            self._cancelled.add(handle.attempt_id)

    @staticmethod
    def _result(outcome: str, text: str, payload: Mapping[str, Any], effects: SideEffects,
                failure: FailureClass | None = None, artifacts: Sequence[ArtifactRef] = ()) -> AttemptResult:
        data = {"outcome": outcome, **dict(payload)}
        usage = Usage.known_zero(provider=str(payload.get("adapter") or "comfyui"))
        if outcome == OUTCOME_PRODUCED:
            quality = {"quality_flags": list(data["quality_flags"])} if data.get("quality_flags") else {}
            return AttemptResult("succeeded", text, data, tuple(artifacts), usage, SideEffects.COMMITTED,
                                 evidence={"outcome": outcome, **quality})
        return AttemptResult("failed", text, data, (), usage, effects, failure or FailureClass.PERMANENT,
                             str(payload.get("error_code") or outcome), evidence=data)

    async def _generate_dots(self, attempt: AttemptInput, request: MediaGenerationRequest) -> MediaGenerationOutcome | None:
        from src.jobs.executors.gpt_dots import GptDotsExecutor
        from src.services.slack_dm_transport import silent_since

        executor = GptDotsExecutor(self.context)
        config = executor._config()
        if not config.get("target") or silent_since(str(config["target"]), str(config.get("bot_id") or "")):
            return None
        # 返事まで 15〜25 分かかることがあるので、最大 40 分待ち、
        # ローカルの生成のために 15 分は残す（150 秒では毎回時間切れでローカルに回っていた）。
        budget = attempt.budget.timeout_seconds
        limit = DOTS_IMAGE_WAIT_SECONDS if budget is None else min(DOTS_IMAGE_WAIT_SECONDS, float(budget) - LOCAL_FALLBACK_RESERVE_SECONDS)
        if limit < 60:
            return None
        prompt = ("次の画像を 1 枚作ってください。画像は補助エージェントに作らせてください（Codex の枠と有料の API は使わない）。"
                  "できた画像ファイルそのものを、この依頼のスレッドの返信に添付し、最後の行に指定の完了印を書いてください。"
                  "文章やリンクだけでは足りません。作れない・添付できないときは、その理由を書いてください。\n"
                  f"内容（英語のプロンプト）: {request.prompt}\n避けること: {request.negative_prompt or 'なし'}\n"
                  f"大きさ: {request.width or '指定なし'} x {request.height or '指定なし'}")
        isolated = replace(attempt, instruction=prompt, system_prompt="", documents=(), workspace=None,
                           output_schema=None, tool_ids=(), interrupted_summary=None,
                           metadata={"require_thread_attachments": True},
                           budget=replace(attempt.budget, timeout_seconds=limit))

        async def discard_progress(_progress: Any) -> None:
            pass

        try:
            handle = await executor.start(isolated)
            result = await asyncio.wait_for(executor.wait(handle, on_progress=discard_progress), timeout=limit)
            files = []
            for artifact in result.artifacts:
                if not artifact.path or not (artifact.metadata or {}).get("gpt_dots_staging"):
                    continue
                path = Path(artifact.path)
                try:
                    suffix = Path(artifact.title).suffix.lower()
                    mime = _MEDIA_TYPES.get(suffix, "")
                    if result.status == "succeeded" and not (result.evidence or {}).get("completion_without_marker") and mime.startswith("image/"):
                        data = await asyncio.to_thread(path.read_bytes)
                        info = await asyncio.to_thread(analyze_image, data)
                        if info is not None:
                            files.append(GeneratedFile(data, "dots" + suffix, mime))
                finally:
                    path.unlink(missing_ok=True)
            if files:
                return MediaGenerationOutcome(OUTCOME_PRODUCED, files=files, submitted=True,
                                              metadata={"adapter": "gpt_dots", "method": "slack_thread_attachment"})
        except Exception as exc:
            logger.info("GPT dots image attempt unavailable: %s", type(exc).__name__)
        return None

    async def wait(self, handle: AttemptHandle, *, on_progress: Any) -> AttemptResult:
        attempt = self._attempts.pop(handle.attempt_id)
        if handle.attempt_id in self._cancelled:
            self._cancelled.discard(handle.attempt_id)
            return AttemptResult("failed", "", None, (), Usage.known_zero(), SideEffects.NONE, FailureClass.CANCELLED)
        self._tasks[handle.attempt_id] = asyncio.current_task()
        try:
            try:
                request = request_from_options(attempt.route.options)
            except (TypeError, ValueError) as exc:
                return self._result(OUTCOME_FAILED, "生成依頼が不正です", {"error_code": "invalid_request",
                                    "detail": str(exc)}, SideEffects.NONE, FailureClass.INVALID_OUTPUT)
            await on_progress(AttemptProgress(f"{request.kind}生成を開始", side_effects=SideEffects.STARTED))
            outcome = None
            if self.adapter is None and _prefer_dots(request):
                outcome = await self._generate_dots(attempt, request)
            adapter_name = "gpt_dots"
            if outcome is None:
                adapter = self.adapter or default_adapter(self.context.config)
                adapter_name = getattr(adapter, "name", "custom")
                outcome = await adapter.generate(request)
            effects = SideEffects.STARTED if outcome.submitted else SideEffects.NONE
            base = {"kind": request.kind, "adapter": adapter_name,
                    "external_ref": outcome.external_ref, **dict(outcome.metadata)}
            if outcome.status == OUTCOME_RESULT_UNKNOWN:
                return self._result(OUTCOME_RESULT_UNKNOWN, "生成結果を確認できませんでした（結果不明）",
                                    {**base, "error_code": outcome.error_code or "adapter_response_unknown",
                                     "detail": outcome.detail}, effects)
            if outcome.status != OUTCOME_PRODUCED or not outcome.files:
                failure = FailureClass.UNAVAILABLE if not outcome.submitted else FailureClass.PERMANENT
                return self._result(OUTCOME_FAILED, "生成に失敗しました",
                                    {**base, "error_code": outcome.error_code or "generation_failed",
                                     "detail": outcome.detail}, effects, failure)
            directory = _staging_dir(attempt.job_id)
            directory.mkdir(parents=True, exist_ok=True)
            artifacts, files, flags = [], [], []
            for item in outcome.files:
                suffix = Path(item.filename).suffix or mimetypes.guess_extension(item.mime_type) or ".bin"
                path = directory / f"{uuid.uuid4().hex}{suffix}"
                with path.open("xb") as target:
                    target.write(item.data)
                digest = hashlib.sha256(item.data).hexdigest()
                is_image = str(item.mime_type).startswith("image/")
                info = await asyncio.to_thread(analyze_image, item.data) if is_image else None
                file_flags = quality_flags_for(request.kind if is_image else "video", info)
                if request.kind == "video" and outcome.metadata.get("method") == FRAME_BATCH_METHOD:
                    file_flags = [*file_flags, QUALITY_FRAMES_INDEPENDENT]
                flags.extend(flag for flag in file_flags if flag not in flags)
                stats = dict(info or {})
                quality = {"quality_flags": file_flags} if file_flags else {}
                meta = {"mime_type": item.mime_type, "media_kind": request.kind, "byte_size": len(item.data),
                        "adapter": base["adapter"], "external_ref": outcome.external_ref,
                        "method": outcome.metadata.get("method"), "staging_owned": True, **stats, **quality}
                artifacts.append(ArtifactRef("file", f"{request.kind}{suffix}", path=str(path), sha256=digest, metadata=meta))
                files.append({"title": f"{request.kind}{suffix}", "sha256": digest, "mime_type": item.mime_type,
                              "byte_size": len(item.data), **stats, **quality})
            payload = {**base, "files": files, "prompt": request.prompt, "negative_prompt": request.negative_prompt,
                       "quality_flags": flags, "review_guidance": REVIEW_GUIDANCE}
            return self._result(OUTCOME_PRODUCED, review_text(request, files, flags), payload,
                                SideEffects.COMMITTED, artifacts=artifacts)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - adapter defects are a failure, never a success
            logger.warning("Agent media generation failed: %s", type(exc).__name__)
            return self._result(OUTCOME_FAILED, "生成に失敗しました", {"error_code": "media_generation_failed",
                                "detail": type(exc).__name__}, SideEffects.STARTED)
        finally:
            self._tasks.pop(handle.attempt_id, None)


