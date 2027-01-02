"""Lossless WebP storage for scanned images, adopted only when proven equivalent.

Follows MediaAtlas ``adoption_units.lighter``: a derived WebP replaces the
original only if every pixel, the ICC profile, EXIF and XMP match and it saves
at least 16 KiB and 5%. JPEG/HEIC/PDF are never re-encoded: they are already
compact, or would lose signatures and text layers.
"""
from __future__ import annotations

import hashlib
import io
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..clip_ingest_storage import publish_new_file

LOSSLESS_MIMES = frozenset({"image/png", "image/bmp", "image/tiff"})
MIN_SAVED_BYTES = 16 * 1024
MIN_SAVED_PERCENT = 5
MAX_PIXELS = 50_000_000
_WEBP_MAX_SIDE = 16383
# Metadata that is reproduced or recorded. Anything else keeps the original.
_KNOWN_INFO = {
    "icc_profile", "exif", "xmp", "XML:com.adobe.xmp", "dpi", "srgb", "gamma", "transparency",
    "interlace", "compression", "resolution", "background",
}
_TIFF_BASIC_TAGS = {
    254, 256, 257, 258, 259, 262, 266, 273, 274, 277, 278, 279, 282, 283, 284, 296, 317, 338, 339, 34675,
}
# Pillow silently ignores unknown chunks (signatures, text after the pixels) and
# opens 16-bit colour as 8-bit, so the PNG itself is inspected.
_PNG_CHUNKS = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"iCCP", b"sRGB", b"gAMA", b"pHYs", b"eXIf", b"bKGD"}


@dataclass(frozen=True)
class LosslessImage:
    data: bytes
    record: dict[str, Any]


def pixel_digest(image: Any) -> str:
    rgba = image.convert("RGBA")
    digest = hashlib.sha256(f"{rgba.width}x{rgba.height}:RGBA:".encode())
    digest.update(rgba.tobytes())
    return digest.hexdigest()


def _png_is_reproducible(raw: bytes) -> bool:
    if raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[24] > 8:
        return False
    position = 8
    while position + 12 <= len(raw):
        length, kind = struct.unpack(">I4s", raw[position:position + 8])
        body = position + 8
        if kind not in _PNG_CHUNKS and not (kind == b"iTXt" and raw[body:body + 18] == b"XML:com.adobe.xmp\x00"):
            return False
        position = body + length + 4
        if kind == b"IEND":
            return position == len(raw)
    return False


def _metadata(image: Any) -> tuple[bytes, bytes, bytes]:
    exif = image.info.get("exif") or b""
    if isinstance(exif, bytes) and exif.startswith(b"Exif\x00\x00"):
        exif = exif[6:]
    xmp = image.info.get("xmp") or image.info.get("XML:com.adobe.xmp") or b""
    if isinstance(xmp, str):
        xmp = xmp.encode("utf-8")
    return image.info.get("icc_profile") or b"", exif, xmp


def lossless_webp(raw: bytes, mime_type: str) -> LosslessImage | None:
    """Return a verified smaller equivalent, or None to keep the original."""

    from PIL import Image

    if mime_type not in LOSSLESS_MIMES or len(raw) <= MIN_SAVED_BYTES:
        return None
    if mime_type == "image/png" and not _png_is_reproducible(raw):
        return None
    with Image.open(io.BytesIO(raw)) as image:
        if (
            getattr(image, "n_frames", 1) != 1
            or image.width * image.height > MAX_PIXELS
            or max(image.size) > _WEBP_MAX_SIDE
            or image.mode not in {"1", "L", "LA", "P", "RGB", "RGBA"}
            or set(image.info) - _KNOWN_INFO
        ):
            return None
        if mime_type == "image/tiff":
            tags = getattr(image, "tag_v2", {})
            if set(tags) - _TIFF_BASIC_TAGS or max(tags.get(258) or (1,)) > 8:
                return None
        # A viewer applies a bare gamma chunk differently from a WebP without one.
        if "gamma" in image.info and not {"icc_profile", "srgb"} & set(image.info):
            return None
        image.load()
        icc, exif, xmp = source_metadata = _metadata(image)
        expected = pixel_digest(image)
        has_alpha = image.mode in {"LA", "RGBA", "P"} or "transparency" in image.info
        options: dict[str, Any] = {}
        if icc:
            options["icc_profile"] = icc
        if exif:
            options["exif"] = b"Exif\x00\x00" + exif
        if xmp:
            options["xmp"] = xmp
        orientation = getattr(image, "tag_v2", {}).get(274, 1) if mime_type == "image/tiff" else 1
        if orientation != 1:
            return None
        output = io.BytesIO()
        image.convert("RGBA" if has_alpha else "RGB").save(
            output, format="WEBP", lossless=True, quality=100, method=4, exact=True, **options
        )
        original_format = image.format
        dpi = image.info.get("dpi")
        size = image.size
    data = output.getvalue()
    saved = len(raw) - len(data)
    if saved < MIN_SAVED_BYTES or saved * 100 < MIN_SAVED_PERCENT * len(raw):
        return None
    with Image.open(io.BytesIO(data)) as derived:
        derived.load()
        if (
            derived.format != "WEBP" or derived.size != size
            or _metadata(derived) != source_metadata or pixel_digest(derived) != expected
        ):
            return None
    record: dict[str, Any] = {
        "recipe": "lossless-webp-v1",
        "original_sha256": hashlib.sha256(raw).hexdigest(),
        "original_size_bytes": len(raw),
        "original_mime_type": mime_type,
        "original_format": original_format,
        "pixel_sha256": expected,
    }
    if dpi:
        record["dpi"] = [float(value) for value in dpi]
    return LosslessImage(data, record)


def write_beside(path: Path, data: bytes) -> Path:
    """Write the derived image next to *path* and re-read it from disk."""

    target = path.with_name(f"{path.stem}.webp")
    if target.exists():
        target = path.with_name(f"{path.stem}-{uuid4().hex}.webp")
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            publish_new_file(temporary, target)
        except FileExistsError:  # Taken since the check above; never overwrite it.
            target = path.with_name(f"{path.stem}-{uuid4().hex}.webp")
            publish_new_file(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    if target.read_bytes() != data:
        target.unlink(missing_ok=True)
        raise OSError("lossless image reread mismatch")
    return target


def stored_pixel_digest(path: Path) -> str:
    from PIL import Image

    with Image.open(path) as image:
        image.load()
        return pixel_digest(image)
