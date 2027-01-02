"""Immutable, content-addressed album images and their display derivatives.

Manual uploads retain their original bytes. The inbox can opt into WebP
before publication. Preview and thumbnail are orientation-correct JPEGs.
Animated images are verified in full and shown by first frame. Dates without
EXIF offset remain camera-local, never assumed UTC.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import uuid
import warnings
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID

from PIL import Image, ImageOps, UnidentifiedImageError

from .app_storage import ensure_workspaces_root
from .docs_media_storage import docs_media_root
from .docs_album_video import (
    AlbumVideoError,
    inspect_album_mp4,
    inspect_album_mp4_path,
    looks_like_mp4,
    transcode_album_mp4,
)

MAX_LOCAL_IMAGE_BYTES = 128 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_FRAMES = 500
MAX_FRAME_PIXELS = 200_000_000
MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "AVIF": "image/avif",
    "HEIF": "image/heif",
}


class AlbumMediaError(ValueError):
    """Image or storage path is invalid."""


@dataclass(frozen=True)
class PreparedAlbumMedia:
    sha256: str
    mime_type: str
    size_bytes: int
    width: int
    height: int
    captured_at: datetime | None
    utc_offset_minutes: int | None
    latitude: float | None
    longitude: float | None
    orientation: int | None


def _webp_source_metadata(data: bytes) -> bytes:
    # Distinguish originals that encode to identical pixels but carry different
    # metadata. The album asset, including GPS, is keyed by the managed SHA.
    source = hashlib.sha256(data).hexdigest()
    return (
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
        f'dc:source="urn:sha256:{source}"/></rdf:RDF>'
    ).encode("ascii")


def _check_directory(path: Path, create: bool) -> None:
    if create:
        path.mkdir(exist_ok=True)
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & 0x400
        or not stat.S_ISDIR(info.st_mode)
    ):
        raise AlbumMediaError("Invalid storage directory")


def album_media_path(
    workspace_root: Path,
    library_id: UUID,
    sha256: str,
    variant: str,
    *,
    create_parent: bool = False,
) -> Path:
    """Return a validated deterministic path; reject links and reparse points."""
    try:
        library = UUID(str(library_id)).hex
    except (ValueError, TypeError, AttributeError) as exc:
        raise AlbumMediaError("Invalid library id") from exc
    if (
        not isinstance(sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", sha256)
        or variant not in {"original", "preview", "thumb"}
    ):
        raise AlbumMediaError("Invalid media path")
    try:
        root = docs_media_root(workspace_root)
        _check_directory(root, False)
        path = root
        for part in (".aoitalk", "docs", "albums", library, sha256):
            path = path / part
            _check_directory(path, create_parent)
        target = path / variant
        try:
            info = target.lstat()
        except FileNotFoundError:
            pass
        else:
            if (
                stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400
                or not stat.S_ISREG(info.st_mode)
            ):
                raise AlbumMediaError("Invalid storage file")
        return target
    except (OSError, ValueError) as exc:
        raise AlbumMediaError("Invalid storage path") from exc


def _publish(target: Path, staged: Path, *, original: bool) -> None:
    # The caller owns and removes the staging link. Never replace a winner.
    try:
        os.link(staged, target)
    except FileExistsError:
        info = target.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or not stat.S_ISREG(info.st_mode)
        ):
            raise AlbumMediaError("Invalid storage file")
        # A Pillow upgrade can change JPEG encoding. Keep a previously
        # published derivative and check the digest for the original.
        if original and _file_digest(target)[0] != target.parent.name:
            raise AlbumMediaError("Stored media does not match")


def _install(target: Path, data: bytes | Path, *, original: bool) -> None:
    if isinstance(data, Path):
        _publish(target, data, original=original)
        return
    temporary = target.parent / (".upload-" + uuid.uuid4().hex)
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _publish(target, temporary, original=original)
    finally:
        temporary.unlink(missing_ok=True)


def _metadata(exif):
    try:
        sub = exif.get_ifd(34665)
    except (KeyError, TypeError, ValueError, OSError):
        sub = {}
    raw = sub.get(36867) or exif.get(36867)
    try:
        captured = datetime.strptime(str(raw), "%Y:%m:%d %H:%M:%S") if raw else None
    except ValueError:
        captured = None
    fraction = str(sub.get(37521) or exif.get(37521) or "")
    if captured is not None and re.fullmatch(r"[0-9]+", fraction):
        captured = captured.replace(microsecond=int(fraction[:6].ljust(6, "0")))
    raw_offset = sub.get(36881) or exif.get(36881)
    match = re.fullmatch(r"([+-])(\d{2}):(\d{2})", str(raw_offset or ""))
    offset = None
    if match and int(match[2]) <= 23 and int(match[3]) < 60:
        offset = (1 if match[1] == "+" else -1) * (int(match[2]) * 60 + int(match[3]))
    try:
        gps = exif.get_ifd(34853)

        def coord(value, ref, positive, negative, limit):
            if ref not in (positive, negative) or len(value) != 3:
                return None
            result = float(value[0]) + float(value[1]) / 60 + float(value[2]) / 3600
            if not 0 <= result <= limit:
                return None
            return -result if ref == negative else result

        lat = coord(gps[2], gps[1], "N", "S", 90)
        lon = coord(gps[4], gps[3], "E", "W", 180)
    except (KeyError, TypeError, ValueError, ZeroDivisionError, OSError, OverflowError):
        lat = lon = None
    orientation = exif.get(274)
    return (
        captured,
        offset,
        lat,
        lon,
        orientation if isinstance(orientation, int) and 1 <= orientation <= 8 else None,
    )


def _jpeg(image: Image.Image, maximum: int) -> bytes:
    image.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
    image = ImageOps.exif_transpose(image)
    # Flatten transparency onto white for predictable JPEG output.
    if image.mode in ("RGBA", "LA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    else:
        image = image.convert("RGB")
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()


def prepare_album_media(
    workspace_root: Path,
    library_id: UUID,
    data: bytes | Path,
    *,
    webp: tuple[int, int] | None = None,
) -> PreparedAlbumMedia:
    """Publish a private staged HTTP upload or a local inbox image."""
    local_image = webp is not None
    if isinstance(data, Path):
        with data.open("rb") as stream:
            header = stream.read(4096)
    else:
        header = data[:4096]
    if not header or (
        local_image and isinstance(data, bytes) and len(data) > MAX_LOCAL_IMAGE_BYTES
    ):
        raise AlbumMediaError("ファイルサイズが不正です。")
    if looks_like_mp4(header):
        return _prepare_video(workspace_root, library_id, data)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(data if isinstance(data, Path) else io.BytesIO(data)) as image:
                fmt, (width, height) = image.format, image.size
                if (
                    (fmt not in MIME and not (local_image and fmt == "MPO"))
                    or width <= 0
                    or height <= 0
                    or width * height > MAX_PIXELS
                ):
                    raise AlbumMediaError("Unsupported image or dimensions")
                image.verify()
            with Image.open(data if isinstance(data, Path) else io.BytesIO(data)) as image:
                frames = getattr(image, "n_frames", 1)
                if frames > MAX_FRAMES or frames * width * height > MAX_FRAME_PIXELS:
                    raise AlbumMediaError("Image has too many frames")
                if fmt == "JPEG" and not local_image:
                    image.draft(None, (1600, 1600))
                for frame in range(frames):
                    image.seek(frame)
                    image.load()
                image.seek(0)
                metadata = _metadata(image.getexif())
                # A camera MPO may contain depth/stereo frames. Its primary
                # photograph is a WebP; the local import ledger preserves the
                # entire original multi-picture container for recovery.
                if (
                    webp is not None
                    and isinstance(data, bytes)
                    and (frames == 1 or fmt == "MPO")
                ):
                    quality, max_edge = webp
                    converted = ImageOps.exif_transpose(image)
                    alpha = (
                        "A" in converted.getbands() or "transparency" in converted.info
                    )
                    converted = converted.convert("RGBA" if alpha else "RGB")
                    converted.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                    out = io.BytesIO()
                    converted.save(
                        out,
                        "WEBP",
                        quality=quality,
                        method=6,
                        xmp=_webp_source_metadata(data),
                    )
                    if fmt == "MPO" or out.tell() < len(data):
                        data = out.getvalue()
                        fmt, (width, height) = "WEBP", converted.size
                        image = converted
                preview = _jpeg(image, 1600)
                thumb = _jpeg(image, 320)
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise AlbumMediaError("Invalid or unsupported image") from exc
    digest, size = _media_digest(data)
    if not workspace_root.exists() and not workspace_root.is_symlink():
        ensure_workspaces_root(workspace_root)
    for variant, content in (
        ("original", data),
        ("preview", preview),
        ("thumb", thumb),
    ):
        _install(
            album_media_path(
                workspace_root, library_id, digest, variant, create_parent=True
            ),
            content,
            original=variant == "original",
        )
    return PreparedAlbumMedia(digest, MIME[fmt], size, width, height, *metadata)


def _prepare_video(
    workspace_root: Path, library_id: UUID, data: bytes | Path
) -> PreparedAlbumMedia:
    digest, size = _media_digest(data)
    if not workspace_root.exists() and not workspace_root.is_symlink():
        ensure_workspaces_root(workspace_root)
    original = album_media_path(
        workspace_root, library_id, digest, "original", create_parent=True
    )
    try:
        # Stage at the album store root. Some FFmpeg builds cannot open paths
        # deep enough to contain both the content hash and a temporary name.
        video = (
            inspect_album_mp4_path(data)
            if isinstance(data, Path)
            else inspect_album_mp4(data, original.parents[2])
        )
    except AlbumVideoError as exc:
        raise AlbumMediaError(str(exc)) from exc
    _install(original, data, original=True)
    thumbnail = album_media_path(workspace_root, library_id, digest, "thumb")
    _install(thumbnail, video.thumbnail, original=False)
    return PreparedAlbumMedia(
        digest,
        "video/mp4",
        size,
        video.width,
        video.height,
        None,
        None,
        None,
        None,
        None,
    )


def _media_digest(data: bytes | Path) -> tuple[str, int]:
    if isinstance(data, bytes):
        return hashlib.sha256(data).hexdigest(), len(data)
    return _file_digest(data)


def _file_digest(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _install_file(target: Path, source: Path, digest: str, size: int) -> None:
    temporary = target.parent / (".upload-" + uuid.uuid4().hex)
    try:
        copied = hashlib.sha256()
        count = 0
        with source.open("rb") as src, temporary.open("xb") as dst:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                dst.write(chunk)
                copied.update(chunk)
                count += len(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        if copied.hexdigest() != digest or count != size:
            raise AlbumMediaError("動画ファイルが変更されました。")
        _publish(target, temporary, original=True)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_local_album_video(
    workspace_root: Path, library_id: UUID, path: Path, *, encoder: str = "libx264"
) -> PreparedAlbumMedia:
    """Publish a trusted immutable staged video, converting when appropriate."""
    if not workspace_root.exists() and not workspace_root.is_symlink():
        ensure_workspaces_root(workspace_root)
    # Validate and create the store before placing an owned conversion directory there.
    try:
        library = UUID(str(library_id)).hex
        store = docs_media_root(workspace_root)
        _check_directory(store, False)
        for part in (".aoitalk", "docs", "albums", library):
            store = store / part
            _check_directory(store, True)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise AlbumMediaError("Invalid storage path") from exc
    stage = store / ("album-convert-" + uuid.uuid4().hex)
    converted = stage / "output.mp4"
    try:
        video = inspect_album_mp4_path(path, allow_hevc=True)
        captured = video.captured_at
        managed = Path(path)
        if video.needs_mobile_transcode():
            stage.mkdir()
            transcode_album_mp4(
                managed, converted, encoder=encoder, maxrate=video.video_maxrate()
            )
            if video.codec != "h264" or not video.fits_mobile_frame() or converted.stat().st_size < video.size_bytes:
                managed = converted
                video = inspect_album_mp4_path(managed)
        digest, size = _file_digest(managed)
        original = album_media_path(
            workspace_root, library_id, digest, "original", create_parent=True
        )
        _install_file(original, managed, digest, size)
        _install(
            album_media_path(workspace_root, library_id, digest, "thumb"),
            video.thumbnail,
            original=False,
        )
        return PreparedAlbumMedia(
            digest,
            "video/mp4",
            size,
            video.width,
            video.height,
            captured,
            0 if captured else None,
            None,
            None,
            None,
        )
    except AlbumVideoError as exc:
        raise AlbumMediaError(str(exc)) from exc
    finally:
        converted.unlink(missing_ok=True)
        if stage.exists():
            stage.rmdir()
