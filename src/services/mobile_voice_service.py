"""Server-side native voice I/O; never records or plays on the server itself."""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections import deque
import copy
import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from time import monotonic
from typing import Any

from src.runtime_paths import HOME_ROOT
from ..features import Features

logger = logging.getLogger(__name__)
MAX_AUDIO_BYTES = 2 * 1024 * 1024
MAX_RECORDING_SECONDS = 30
MAX_SPEECH_CHARS = 500
# How long speech waits for the ones before it, and how long an unused voice model stays loaded.
SPEECH_WAIT_SECONDS = 60
# The first line can wait for a large voice model to be read into the GPU: Drama 3 v2 took up to 215 seconds.
SPEECH_LIMIT_SECONDS = 600
IDLE_UNLOAD_SECONDS = 600
# What the Irodori models, the codec and one synthesis take, as measured, with some room.
SPEECH_VRAM_GB = 6.0
MIME_SUFFIXES = {
    "audio/mp4": ".m4a",
    "audio/m4a": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/wav": ".wav",
    "audio/webm": ".webm",
}
MIME_DEMUXERS = {
    "audio/mp4": "mov",
    "audio/m4a": "mov",
    "audio/x-m4a": "mov",
    "audio/wav": "wav",
    "audio/webm": "matroska,webm",
}


class MobileVoiceError(Exception):
    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


def decode_recording(encoded: str, mime_type: str) -> bytes:
    """Bound both the upload and decoded PCM; do not trust compressed duration."""
    if mime_type not in MIME_SUFFIXES:
        raise MobileVoiceError("対応していない録音形式です。", 422)
    try:
        audio = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise MobileVoiceError("録音データが不正です。", 422) from exc
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        raise MobileVoiceError("録音データのサイズが上限を超えているか、空です。", 413)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MobileVoiceError("サーバーに音声デコード用のffmpegがありません。")
    root = HOME_ROOT / ".local" / "mobile-voice"
    root.mkdir(parents=True, exist_ok=True)
    # A seekable input is necessary for AAC/M4A written by Android/iOS.
    with tempfile.TemporaryDirectory(prefix="recording-", dir=root) as folder:
        path = Path(folder) / ("input" + MIME_SUFFIXES[mime_type])
        path.write_bytes(audio)
        try:
            result = subprocess.run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-f",
                    MIME_DEMUXERS[mime_type],
                    "-i",
                    str(path),
                    "-t",
                    str(MAX_RECORDING_SECONDS + 1),
                    "-vn",
                    "-f",
                    "s16le",
                    "-acodec",
                    "pcm_s16le",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "pipe:1",
                ],
                capture_output=True,
                check=True,
                timeout=20,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise MobileVoiceError(
                "録音データを読み取れませんでした。もう一度話してください。", 422
            ) from exc
    pcm = result.stdout
    if len(pcm) > int((MAX_RECORDING_SECONDS + 0.5) * 32000):
        raise MobileVoiceError("1回の録音は30秒までです。", 413)
    if len(pcm) < 6400:
        return b""
    return pcm


class SpeechQueue:
    """One synthesis at a time: a person's first, in the order they came, then what is prepared ahead."""

    def __init__(self) -> None:
        self._busy = False
        self._waiting: tuple[deque[asyncio.Future[None]], ...] = (deque(), deque())

    def locked(self) -> bool:
        return self._busy

    async def acquire(self, *, background: bool = False) -> None:
        if not self._busy:
            self._busy = True
            return
        turn = asyncio.get_running_loop().create_future()
        line = self._waiting[background]
        line.append(turn)
        try:
            await turn
        except asyncio.CancelledError:
            if turn.done() and not turn.cancelled():
                self.release()
            else:
                line.remove(turn)
            raise

    def release(self) -> None:
        for line in self._waiting:
            while line:
                if not (turn := line.popleft()).done():
                    turn.set_result(None)
                    return
        self._busy = False


class MobileVoiceService:
    """Reuse the configured ASR and character TTS engines, isolated from Web audio.

    Native model calls remain serialized even when the HTTP client disconnects:
    cancelling an await cannot stop a GPU worker thread safely.
    """

    def __init__(self, server: Any):
        self.server = server
        self._asr: Any = None
        self._asr_key: str | None = None
        self._tts: Any = None
        self._tts_key: str | None = None
        self._asr_lock = asyncio.Lock()
        self._tts_queue = SpeechQueue()
        self._tts_used = 0.0  # Someone's own speech, not what is prepared ahead.
        self._tts_unload: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    @property
    def loaded(self) -> bool:
        """Whether a voice engine is held now."""
        return self._tts is not None

    def capabilities(self) -> dict[str, Any]:
        from ..audio.manager import SpeechRecognitionManager

        cfg = self.server.config.get("speech_recognition", {}) or {}
        return {
            "input_enabled": Features.voice_input() and bool(shutil.which("ffmpeg")),
            "output_enabled": Features.tts_output(),
            "recognition_engine": str(cfg.get("current_engine") or "whisper"),
            "recognition_engines": SpeechRecognitionManager.local_engines(),
            "max_recording_seconds": MAX_RECORDING_SECONDS,
            "max_speech_chars": MAX_SPEECH_CHARS,
        }

    async def _serial(self, lock: asyncio.Lock | SpeechQueue, operation: Any, *, wait: float = 2,
                      limit: float = 120, **priority: bool) -> Any:
        try:
            await asyncio.wait_for(lock.acquire(**priority), timeout=wait)
        except asyncio.TimeoutError as exc:
            raise MobileVoiceError(
                "サーバーの音声処理が使用中です。少し後に再試行してください。", 429
            ) from exc

        async def work() -> Any:
            try:
                return await operation()
            finally:
                lock.release()

        task = self._detach(work())
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=limit)
        except asyncio.TimeoutError as exc:
            raise MobileVoiceError(
                "サーバーの音声処理がタイムアウトしました。"
            ) from exc

    def _detach(self, work: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(work)
        self._tasks.add(task)

        def done(finished: asyncio.Task[Any]) -> None:
            self._tasks.discard(finished)
            if not finished.cancelled():
                finished.exception()  # Consume detached failure after a client cancellation.

        task.add_done_callback(done)
        return task

    async def transcribe(self, encoded: str, mime_type: str) -> str:
        if not Features.voice_input():
            raise MobileVoiceError("このサーバーでは音声入力が無効です。", 403)

        async def work() -> str:
            def recognize() -> str:
                from ..audio.manager import SpeechRecognitionManager

                pcm = decode_recording(encoded, mime_type)
                if not pcm:
                    return ""
                cfg = copy.deepcopy(
                    self.server.config.get("speech_recognition", {}) or {}
                )
                key = json.dumps(cfg, sort_keys=True, default=str)
                if self._asr is None or key != self._asr_key:
                    self._asr = SpeechRecognitionManager(
                        str(cfg.get("current_engine") or "whisper"), cfg
                    )
                    self._asr_key = key
                # Manager's legacy validation cache keys only the byte count, not
                # audio content. Separate utterances must not share that verdict.
                self._asr._validation_cache.clear()
                return str(
                    self._asr.recognize(
                        pcm, sample_rate=16000, channels=1, sample_width=2
                    )
                    or ""
                ).strip()

            return await asyncio.to_thread(recognize)

        try:
            return await self._serial(self._asr_lock, work)
        except MobileVoiceError:
            raise
        except Exception as exc:
            logger.exception("Native voice recognition failed")
            raise MobileVoiceError(
                "サーバーの音声認識に失敗しました。音声認識エンジンの設定を確認してください。"
            ) from exc

    def _on_gpu(self, character: dict[str, Any]) -> bool:
        settings = (self.server.config.get("tts_settings", {}) or {}).get("irodori_tts") or {}
        return (character.get("voice") or {}).get("engine") == "irodori_tts" and settings.get("use_gpu") is not False

    async def _check_room(self) -> None:
        """A model that does not fit would push the ones of other programs out of the GPU."""
        from .model_lab.runtime import query_free_vram_gb

        free = await asyncio.to_thread(query_free_vram_gb)
        if free is not None and free < SPEECH_VRAM_GB:
            raise MobileVoiceError(
                f"GPUの空きが足りないため、今は読み上げられません（空き {free:.1f}GB）。画像生成やローカルLLMが終わってから試してください。"
            )

    async def _unload(self) -> None:
        if self._tts_unload is not None:
            self._tts_unload.cancel()
            self._tts_unload = None
        if self._tts is not None:
            manager, self._tts = self._tts, None
            await manager.cleanup()

    def _unload_later(self) -> None:
        if self._tts_unload is not None:
            self._tts_unload.cancel()

        async def unload() -> None:
            await self._serial(self._tts_queue, self._unload, wait=SPEECH_WAIT_SECONDS, background=True)

        self._tts_unload = asyncio.get_running_loop().call_later(IDLE_UNLOAD_SECONDS, lambda: self._detach(unload()))

    async def make_way(self) -> None:
        """Give the GPU back at once, unless someone listened in the last minutes."""
        if self._tts_unload is not None and monotonic() - self._tts_used > IDLE_UNLOAD_SECONDS:
            await self._serial(self._tts_queue, self._unload, wait=SPEECH_WAIT_SECONDS, background=True)

    async def prepare(self, delay: float = 45) -> None:
        """Read the libraries of the character voice after startup. From the disk they take minutes."""
        await asyncio.sleep(delay)

        def read() -> None:
            from ..tts import engine_bootstrap  # noqa: F401
            from ..tts.engines import irodori_tts_engine  # noqa: F401
            from ..vendor.irodori_tts_v5 import inference_runtime  # noqa: F401
            from transformers import AutoModel, AutoTokenizer  # noqa: F401
            import dacvae  # noqa: F401
            import silentcipher  # noqa: F401

        try:
            await asyncio.to_thread(read)
        except ImportError:
            logger.info("The character voice is not installed here")

    def warm(self, character_name: str) -> None:
        """Load the character's voice now, so that the first line is not the one that waits for it."""
        if not self.loaded and not self._tts_queue.locked():
            self._detach(self.synthesize("うん。", character_name))

    async def synthesize(self, text: str, character_name: str, *, background: bool = False) -> bytes:
        if not Features.tts_output():
            raise MobileVoiceError("このサーバーでは読み上げが無効です。", 403)
        if not background:
            self._tts_used = monotonic()

        def engines() -> tuple[Any, Any]:
            from ..tts import engine_bootstrap, manager_factory

            return engine_bootstrap, manager_factory

        async def work() -> bytes:
            # The first import reads the client libraries of every engine from the disk.
            bootstrap, factory = await asyncio.to_thread(engines)
            config = self.server.config
            character = await bootstrap.resolve_character_config_async(config, character_name)
            if not character:
                raise MobileVoiceError("キャラクターの音声設定が見つかりません。", 404)
            key = json.dumps([character_name, character], sort_keys=True, default=str)
            if self._tts is None or self._tts_key != key:
                await self._unload()
                if self._on_gpu(character):
                    await self._check_room()
                manager = factory.create_session_tts_manager(config)
                try:
                    await bootstrap.bootstrap_session_tts_manager(
                        manager,
                        config=config,
                        character_name=character_name,
                        character_config=character,
                    )
                except BaseException:
                    await manager.cleanup()
                    raise
                self._tts, self._tts_key = manager, key
            try:
                audio = await self._tts.synthesize(text, character_name=character_name)
            finally:
                if self._on_gpu(character):
                    self._unload_later()
            if not audio:
                raise MobileVoiceError(
                    "読み上げ音声を生成できませんでした。サーバーのTTSエンジンを確認してください。"
                )
            if len(audio) > 20 * 1024 * 1024:
                raise MobileVoiceError("読み上げ音声が長すぎます。", 413)
            return audio

        try:
            return await self._serial(
                self._tts_queue, work, wait=SPEECH_WAIT_SECONDS, limit=SPEECH_LIMIT_SECONDS, background=background,
            )
        except MobileVoiceError:
            raise
        except Exception as exc:
            logger.exception("Native character speech synthesis failed")
            raise MobileVoiceError(
                "サーバーの読み上げに失敗しました。キャラクターの音声設定とTTSエンジンを確認してください。"
            ) from exc

    async def close(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._unload()
        self._asr = None
