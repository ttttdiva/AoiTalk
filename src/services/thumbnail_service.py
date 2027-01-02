"""Shared image and video thumbnail generation."""
from __future__ import annotations

import io
import logging
import os
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)


def build_image_thumbnail(path: Path, size: int, *, format_policy: str = "docs") -> tuple[bytes, str]:
    from PIL import Image, ImageOps

    with Image.open(path) as image:
        # Request reduced decoding (JPEG) before EXIF rotation or conversion
        # can force Pillow to allocate a second full-resolution image.
        image.thumbnail((size, size), Image.Resampling.LANCZOS)
        image = ImageOps.exif_transpose(image)
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGB")
        output = io.BytesIO()
        if format_policy == "files":
            fmt = "PNG" if image.mode == "RGBA" else "JPEG"
            image.save(output, format=fmt, **({"quality": 82, "optimize": True} if fmt == "JPEG" else {}))
            return output.getvalue(), "image/png" if fmt == "PNG" else "image/jpeg"
        try:
            image.save(output, format="WEBP", quality=82)
            return output.getvalue(), "image/webp"
        except (OSError, ValueError, KeyError):
            output = io.BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=82)
            return output.getvalue(), "image/jpeg"


def generate_video_frame(video_path: Path, cache_path: Path, *, width: int = 480, force: bool = False) -> Path | None:
    if not video_path.is_file():
        return None
    if not force and cache_path.is_file() and cache_path.stat().st_mtime >= video_path.stat().st_mtime:
        return cache_path
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=f".{cache_path.stem}.", suffix=f".tmp{cache_path.suffix}", dir=cache_path.parent, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        for seek in ("1", "0"):
            result = subprocess.run(
                ["ffmpeg", "-y", "-ss", seek, "-i", str(video_path), "-vframes", "1", "-vf", f"scale={width}:-1", "-q:v", "2", str(temp_path)],
                capture_output=True, timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode == 0 and temp_path.is_file() and temp_path.stat().st_size:
                os.replace(temp_path, cache_path)
                return cache_path
        logger.warning("FFmpeg failed to generate thumbnail for %s", video_path)
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("FFmpeg thumbnail unavailable for %s", video_path, exc_info=True)
    finally:
        temp_path.unlink(missing_ok=True)
    return None
