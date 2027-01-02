"""アップロード画像の検証と保存形式の正規化。"""
from __future__ import annotations

import io
import warnings

from PIL import Image, UnidentifiedImageError

MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000
MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp", "BMP": "image/bmp"}


class ImageValidationError(ValueError):
    pass


def prepare_image(data: bytes, preserve_original: bool = False):
    if not data or len(data) > MAX_BYTES:
        raise ImageValidationError("Image size is invalid")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as im:
                fmt = im.format
                width, height = im.size
                if fmt not in MIME or width <= 0 or height <= 0 or width * height > MAX_PIXELS:
                    raise ImageValidationError("Unsupported image or dimensions")
                animated = getattr(im, "is_animated", False) or fmt == "GIF"
                im.verify()
            # Verify all frames as well, including APNG/GIF.
            with Image.open(io.BytesIO(data)) as im:
                frames = getattr(im, "n_frames", 1)
                if frames > 500 or frames * width * height > 200_000_000:
                    raise ImageValidationError("Image has too many frames")
                for frame in range(frames):
                    im.seek(frame)
                    im.load()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImageValidationError("Invalid image") from exc
    stored, mime = data, MIME[fmt]
    if not preserve_original and not animated:
        try:
            with Image.open(io.BytesIO(data)) as im:
                out = io.BytesIO()
                im.save(out, format="WEBP", lossless=True, method=4, exact=True)
                candidate = out.getvalue()
                if len(candidate) < len(data):
                    stored, mime = candidate, "image/webp"
        except Exception:
            pass  # A conversion failure must retain the verified original.
    return stored, mime, width, height
