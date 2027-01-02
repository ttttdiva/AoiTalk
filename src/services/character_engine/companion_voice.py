"""台詞の音声。文と声の設定が同じ間は、一度作った物を cache/companion-voice から返す。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import shutil
from typing import Any
from uuid import UUID, uuid4

from src.runtime_paths import HOME_ROOT
from ..mobile_voice_service import MobileVoiceError

logger = logging.getLogger(__name__)

ROOT = HOME_ROOT / "cache" / "companion-voice"
#: 裏で作り始める時に要る空き。モデルが載っている間は、ほかの仕事に残す分だけを見る。
_FREE_GB, _FREE_LOADED_GB = 10.0, 5.0


async def settings_mark(config: Any, slug: str) -> str:
    """声の設定。これが変われば、作り直す。"""
    from importlib import import_module

    # 初回の import は、全部の読み上げ方式のライブラリをディスクから読む。
    bootstrap = await asyncio.to_thread(import_module, "src.tts.engine_bootstrap")
    voice = (await bootstrap.resolve_character_config_async(config, slug) or {}).get("voice") or {}
    engine = ((config.get("tts_settings", {}) if config else {}) or {}).get(str(voice.get("engine") or ""), {})
    return json.dumps([voice, engine], sort_keys=True, ensure_ascii=False, default=str)


def place(character_id: UUID, mark: str, said: str) -> Path:
    return ROOT / str(character_id) / f"{hashlib.sha256(f'{said}\n{mark}'.encode()).hexdigest()}.ogg"


def made(character_id: UUID) -> set[str]:
    """このキャラクターの、もうある音声のファイル名。"""
    try:
        return set(os.listdir(ROOT / str(character_id)))
    except FileNotFoundError:
        return set()


def speakable(said: str) -> bool:
    return "{" not in said


def _save(path: Path, wav: bytes) -> None:
    import soundfile

    samples, rate = soundfile.read(io.BytesIO(wav), dtype="float32", always_2d=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{uuid4().hex}.part")
    try:
        soundfile.write(part, samples.mean(axis=1), rate, format="OGG", subtype="VORBIS")
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


#: 作っている最中の音声。同じ物を二度作らない。
_MAKING: dict[tuple[Path, bool], asyncio.Task[Path]] = {}


async def audio(server: Any, character_id: UUID, slug: str, said: str, *, background: bool = False, mark: str | None = None) -> Path:
    """台詞の音声ファイル。無ければ作る。"""
    if not speakable(said):
        raise MobileVoiceError("差し込みのある台詞は、言葉が決まってから読み上げます。")
    path = place(character_id, mark if mark is not None else await settings_mark(server.config, slug), said)
    if await asyncio.to_thread(path.is_file):
        return path
    runtime = getattr(server, "_mobile_voice_service", None)
    if runtime is None:
        raise MobileVoiceError("このサーバーでは読み上げが無効です。")

    async def render() -> Path:
        wav = await runtime.synthesize(said, slug, background=background)
        await asyncio.to_thread(_save, path, wav)
        return path

    task = _MAKING.get((path, background))
    if task is None:
        task = _MAKING[path, background] = asyncio.create_task(render())
        task.add_done_callback(lambda ended: (_MAKING.pop((path, background), None), ended.cancelled() or ended.exception()))
    return await asyncio.shield(task)


def forget(character_id: UUID, keep: set[str] | None = None) -> None:
    """消したキャラクターの音声と、``keep`` を渡した時はもう使わない音声を消す。"""
    folder = ROOT / str(character_id)
    if keep is None:
        shutil.rmtree(folder, ignore_errors=True)
        return
    for name in made(character_id) - keep:
        if name.endswith(".ogg"):
            (folder / name).unlink(missing_ok=True)


async def gpu_is_free(config: Any, *, loaded: bool) -> bool:
    """ほかに GPU を使う仕事が無いか。分からない時は、空いていないと見る。"""
    from ..comfyui_service import get_comfyui_service
    from ..model_lab.runtime import query_free_vram_gb

    free = await asyncio.to_thread(query_free_vram_gb)
    if free is None or free < (_FREE_LOADED_GB if loaded else _FREE_GB):
        return False
    try:
        async with asyncio.timeout(5):
            queue = await get_comfyui_service(config).queue()
    except Exception:  # ComfyUI は止まっている。
        return True
    return not (queue.get("queue_running") or queue.get("queue_pending"))
