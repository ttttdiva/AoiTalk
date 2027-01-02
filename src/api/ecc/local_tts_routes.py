"""chibi-tts 学習声 GGUF 配信ルート。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from src.runtime_paths import HOME_ROOT
from src.api.operations import Depends, Operations
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse

logger = logging.getLogger(__name__)

VOICE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
DEFAULT_RUNTIME_VERSION = "0.2.0"
ENV_CHIBI_VOICES_DIR = "AOITALK_CHIBI_VOICES_DIR"

_REPO_VOICES_DIR = HOME_ROOT / "data" / "chibi-voices"
_SIBLING_VOICES_DIR = (
    HOME_ROOT.parent / "75_Irodori_Studio_diva" / "workspace" / "chibi-voices"
)

# (resolved_path_str, st_mtime_ns, st_size) -> sha256_hex
_SHA256_CACHE: dict[tuple[str, int, int], str] = {}
_SHA256_CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class _VoiceModelEntry:
    voice_id: str
    display_name: str
    filename: str
    size: int
    sha256: str
    voices_in_model: list[str]
    download_path: str
    runtime_version: str
    file_path: Path

    def to_payload(self) -> dict[str, Any]:
        return {
            "id": self.voice_id,
            "display_name": self.display_name,
            "filename": self.filename,
            "size": self.size,
            "sha256": self.sha256,
            "voices_in_model": list(self.voices_in_model),
            "download_path": self.download_path,
            "runtime_version": self.runtime_version,
        }


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except (OSError, ValueError):
        return False


def _validate_voice_id(voice_id: str) -> str:
    if not isinstance(voice_id, str) or not VOICE_ID_PATTERN.fullmatch(voice_id):
        raise HTTPException(status_code=400, detail="Invalid voice_id")
    return voice_id


def _compute_sha256(file_path: Path, stat_result: os.stat_result) -> str:
    resolved = file_path.resolve()
    cache_key = (str(resolved), stat_result.st_mtime_ns, stat_result.st_size)
    cached = _SHA256_CACHE.get(cache_key)
    if cached is not None:
        return cached

    hasher = hashlib.sha256()
    with resolved.open("rb") as fh:
        while True:
            chunk = fh.read(_SHA256_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    digest = hasher.hexdigest()
    _SHA256_CACHE[cache_key] = digest
    return digest


def _find_gguf_file(voice_dir: Path, voice_id: str) -> Path | None:
    preferred = voice_dir / f"chibi-tts-{voice_id}-int4.gguf"
    if preferred.is_file() and _is_within(preferred, voice_dir):
        return preferred.resolve()

    candidates: list[Path] = []
    try:
        for child in voice_dir.iterdir():
            if (
                child.is_file()
                and child.suffix.lower() == ".gguf"
                and _is_within(child, voice_dir)
            ):
                candidates.append(child)
    except OSError as exc:
        logger.warning("chibi voice directory scan failed (%s): %s", voice_dir, exc)
        return None

    if not candidates:
        return None
    candidates.sort(key=lambda p: p.name.lower())
    return candidates[0].resolve()


def _load_voice_metadata(voice_dir: Path) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    # Read metadata.json first, then overlay manifest.json if present.
    for meta_name in ("metadata.json", "manifest.json"):
        meta_path = voice_dir / meta_name
        if not meta_path.is_file() or not _is_within(meta_path, voice_dir):
            continue
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Failed to parse %s: %s", meta_path, exc)
            continue
        if isinstance(raw, dict):
            merged.update(raw)
    return merged


def _has_any_gguf(root: Path) -> bool:
    if not root.is_dir():
        return False
    try:
        for child in root.iterdir():
            if not child.is_dir():
                continue
            if not VOICE_ID_PATTERN.fullmatch(child.name):
                continue
            if not _is_within(child, root):
                continue
            if _find_gguf_file(child, child.name) is not None:
                return True
    except OSError:
        return False
    return False


def _candidate_voice_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()

    def _add(candidate: Path) -> None:
        try:
            resolved = candidate.resolve()
        except OSError:
            return
        if resolved in seen or not resolved.is_dir():
            return
        seen.add(resolved)
        roots.append(resolved)

    env_dir = os.environ.get(ENV_CHIBI_VOICES_DIR, "").strip()
    if env_dir:
        _add(Path(env_dir))

    _add(_REPO_VOICES_DIR)

    if _has_any_gguf(_SIBLING_VOICES_DIR):
        _add(_SIBLING_VOICES_DIR)

    return roots


def _build_voice_entry(voice_dir: Path, voice_id: str) -> _VoiceModelEntry | None:
    gguf_path = _find_gguf_file(voice_dir, voice_id)
    if gguf_path is None:
        return None

    try:
        stat_result = gguf_path.stat()
    except OSError as exc:
        logger.warning("Failed to stat %s: %s", gguf_path, exc)
        return None

    sha256 = _compute_sha256(gguf_path, stat_result)
    meta = _load_voice_metadata(voice_dir)

    raw_display = meta.get("display_name")
    display_name = (
        raw_display.strip()
        if isinstance(raw_display, str) and raw_display.strip()
        else voice_id
    )

    raw_voices = meta.get("voices_in_model")
    if isinstance(raw_voices, list):
        voices_in_model = [
            v.strip() for v in raw_voices if isinstance(v, str) and v.strip()
        ]
    else:
        voices_in_model = []
    if not voices_in_model:
        voices_in_model = [voice_id]

    raw_runtime = meta.get("runtime_version")
    runtime_version = (
        raw_runtime.strip()
        if isinstance(raw_runtime, str) and raw_runtime.strip()
        else DEFAULT_RUNTIME_VERSION
    )

    return _VoiceModelEntry(
        voice_id=voice_id,
        display_name=display_name,
        filename=gguf_path.name,
        size=stat_result.st_size,
        sha256=sha256,
        voices_in_model=voices_in_model,
        download_path=f"/api/local-tts/voices/{voice_id}/model.gguf",
        runtime_version=runtime_version,
        file_path=gguf_path,
    )


def _discover_voices() -> list[_VoiceModelEntry]:
    entries_by_id: dict[str, _VoiceModelEntry] = {}

    for root in _candidate_voice_roots():
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            logger.warning("Failed to list chibi voices root %s: %s", root, exc)
            continue

        for child in children:
            if not child.is_dir():
                continue
            voice_id = child.name
            if voice_id in entries_by_id:
                continue
            if not VOICE_ID_PATTERN.fullmatch(voice_id):
                continue
            if not _is_within(child, root):
                continue
            entry = _build_voice_entry(child, voice_id)
            if entry is not None:
                entries_by_id[voice_id] = entry

    return [entries_by_id[vid] for vid in sorted(entries_by_id)]


def _find_voice(voice_id: str) -> _VoiceModelEntry | None:
    for root in _candidate_voice_roots():
        voice_dir = root / voice_id
        if not voice_dir.is_dir() or not _is_within(voice_dir, root):
            continue
        entry = _build_voice_entry(voice_dir, voice_id)
        if entry is not None:
            return entry
    return None


def build_local_tts_router(require_auth: Callable[..., Any]) -> Operations:
    """chibi-tts 学習声 GGUF 配信ルーターを構築する。"""

    local_tts_router = Operations(
        prefix="/api/local-tts",
        tags=["local-tts"],
    )

    @local_tts_router.get("/voices")
    async def list_local_tts_voices(
        request: Request,
        _=Depends(require_auth),
    ):
        """利用可能な学習声 GGUF の一覧を返す。"""
        voices = [entry.to_payload() for entry in _discover_voices()]
        return JSONResponse(content={"voices": voices})

    @local_tts_router.get("/voices/{voice_id}/model.gguf")
    async def download_local_tts_voice_model(
        voice_id: str,
        request: Request,
        _=Depends(require_auth),
    ):
        """指定された学習声の GGUF モデルファイルを配信する。"""
        validated_id = _validate_voice_id(voice_id)
        entry = _find_voice(validated_id)
        if entry is None or not entry.file_path.is_file():
            raise HTTPException(status_code=404, detail="Voice model not found")

        return FileResponse(
            path=entry.file_path,
            media_type="application/octet-stream",
            filename=entry.filename,
            headers={
                "X-Content-SHA256": entry.sha256,
                "Cache-Control": "private, no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return local_tts_router
