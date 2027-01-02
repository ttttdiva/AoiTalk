"""Filesystem boundary for the opt-in Docs album inbox."""

import hashlib
import io
import os
import stat
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from .docs_album_media import (
    MAX_LOCAL_IMAGE_BYTES,
    AlbumMediaError,
    album_media_path,
)
from .docs_media_storage import docs_media_root
from .storage_io import check_io_cancelled
from .pinned_storage import (
    make_asset_directory,
    open_asset,
    pinned_parent,
    publish_asset,
    remove_asset,
    remove_verified_asset,
)
from .storage_roots import (
    StorageError,
    StorageRoot,
    assert_no_links,
    is_link,
    relative_parts,
)

PREFIX = "AOITALK_DOCS_ALBUM_IMPORT_"
SUFFIXES = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".avif",
    ".heif",
    ".heic",
    ".mpo",
    ".mp4",
}
TEMP_SUFFIXES = {".tmp", ".part", ".partial", ".crdownload", ".download"}
MAX_LOCAL_VIDEO_BYTES = 64 * 1024**3
STREAM_CHUNK_BYTES = 1024 * 1024


def _source_limit(name: str) -> int:
    return (
        MAX_LOCAL_VIDEO_BYTES
        if Path(name).suffix.lower() == ".mp4"
        else MAX_LOCAL_IMAGE_BYTES
    )


class InboxError(ValueError):
    """An inbox precondition failed. Leave the source untouched."""


def _directory(value: str) -> Path:
    path = Path(value)
    if (
        not path.is_absolute()
        or path == Path(path.anchor)
        or ".." in path.parts
        or path.anchor.startswith(("\\\\?\\", "\\\\.\\"))
    ):
        raise InboxError("Expected an absolute, non-root directory")
    for part in path.parts[1:]:
        relative_parts(part)
    path = assert_no_links(path)
    if not path.is_dir():
        raise InboxError("Expected an existing directory")
    return path


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _overlap(left: Path, right: Path) -> bool:
    # Match aliases of an existing directory as well as lexical containment.
    if left.is_relative_to(right) or right.is_relative_to(left):
        return True
    return any(
        directory.exists()
        and any(
            parent.exists() and parent.samefile(directory) for parent in other.parents
        )
        for directory, other in ((left, right), (right, left))
    ) or (left.exists() and right.exists() and left.samefile(right))


@dataclass(frozen=True)
class InboxDirectory(StorageRoot):
    expected_identity: tuple[int, int] = (0, 0)

    def require_online(self, *, write: bool = False) -> Path:
        path = super().require_online(write=write)
        if _identity(path.lstat()) != self.expected_identity:
            raise InboxError("Configured directory changed")
        return path


@dataclass(frozen=True)
class InboxSettings:
    owner_id: UUID
    inbox: InboxDirectory
    archive: InboxDirectory
    interval: int
    quality: int
    max_edge: int
    video_encoder: str = "libx264"

    @classmethod
    def load(cls, workspace_root: Path):
        enabled = os.getenv(PREFIX + "ENABLED", "false").strip().lower()
        if enabled in {"false", "0", "off", "no", ""}:
            return None
        if enabled not in {"true", "1", "on", "yes"}:
            raise InboxError("Invalid enabled setting")
        try:
            owner = UUID(os.getenv(PREFIX + "OWNER_USER_ID", "").strip())
            interval = int(os.getenv(PREFIX + "INTERVAL_SECONDS", "60"))
            quality = int(os.getenv(PREFIX + "WEBP_QUALITY", "78"))
            max_edge = int(os.getenv(PREFIX + "WEBP_MAX_EDGE", "2560"))
            video_encoder = os.getenv(PREFIX + "VIDEO_ENCODER", "libx264").strip()
            if (
                not owner.int
                or not 1 <= interval <= 86400
                or not 1 <= quality <= 100
                or not 1 <= max_edge <= 8192
                or video_encoder not in {"libx264", "h264_nvenc"}
            ):
                raise InboxError("Import configuration out of range")
            inbox = _directory(os.getenv(PREFIX + "INBOX", ""))
            archive = _directory(os.getenv(PREFIX + "ARCHIVE", ""))
            workspace_root = assert_no_links(workspace_root, allow_missing=True)
            media_root = docs_media_root(workspace_root)
            if any(
                _overlap(left, right)
                for left, right in (
                    (inbox, archive),
                    (inbox, workspace_root),
                    (archive, workspace_root),
                    (inbox, media_root),
                    (archive, media_root),
                )
            ):
                raise InboxError("Overlapping album directories")
            inbox_root = InboxDirectory(
                "album-inbox",
                "",
                str(inbox),
                external=False,
                expected_identity=_identity(inbox.lstat()),
            )
            archive_root = InboxDirectory(
                "album-archive",
                "",
                str(archive),
                external=False,
                expected_identity=_identity(archive.lstat()),
            )
        except (OSError, ValueError, RuntimeError, StorageError) as exc:
            raise InboxError("Invalid import configuration") from exc
        return cls(
            owner, inbox_root, archive_root, interval, quality, max_edge, video_encoder
        )

    def require_current(self, workspace_root: Path):
        if self != self.load(workspace_root):
            raise InboxError("Import configuration changed")


@dataclass(frozen=True)
class SourceStamp:
    identity: tuple[int, int]
    size: int
    mtime_ns: int
    identity_time_ns: int

    @classmethod
    def from_stat(cls, info, *, max_bytes=MAX_LOCAL_IMAGE_BYTES):
        if (
            not stat.S_ISREG(info.st_mode)
            or is_link(info)
            or info.st_nlink != 1
            or not 0 < info.st_size <= max_bytes
        ):
            raise InboxError("Source is not an eligible regular file")
        # Python 3.12 on Windows can report birth time for lstat().st_ctime
        # and NTFS change time for fstat().st_ctime. Compare the same clock.
        identity_time = (
            getattr(info, "st_birthtime_ns", info.st_ctime_ns)
            if os.name == "nt"
            else info.st_ctime_ns
        )
        return cls(_identity(info), info.st_size, info.st_mtime_ns, identity_time)

    def check(self, info, *, max_bytes=MAX_LOCAL_IMAGE_BYTES):
        if self != self.from_stat(info, max_bytes=max_bytes):
            raise InboxError("Source changed")


def observe_sources(settings: InboxSettings, previous: dict[str, SourceStamp]):
    stamps = {}
    ready = []
    old_enough = time.time_ns() - settings.interval * 1_000_000_000
    with (
        pinned_parent(settings.inbox, ".album-import-scan") as (fd, inbox, _),
        os.scandir(inbox if fd is None else fd) as entries,
    ):
        root_info = inbox.lstat() if fd is None else os.fstat(fd)
        if _identity(root_info) != settings.inbox.expected_identity:
            raise InboxError("Inbox changed")
        for entry in entries:
            name = entry.name
            path = Path(name)
            if (
                name.startswith((".", "~"))
                or path.suffix.lower() not in SUFFIXES
                or Path(path.stem).suffix.lower() in TEMP_SUFFIXES
            ):
                continue
            try:
                if relative_parts(name) != (name,):
                    continue
                name.encode("utf-8")
                # DirEntry.stat can report zero inode/link count on Windows.
                info = (
                    (inbox / name).lstat()
                    if fd is None
                    else os.stat(name, dir_fd=fd, follow_symlinks=False)
                )
                stamp = SourceStamp.from_stat(info, max_bytes=_source_limit(name))
            except (OSError, InboxError, StorageError, UnicodeError):
                continue
            stamps[name] = stamp
            if previous.get(name) == stamp and stamp.mtime_ns <= old_enough:
                ready.append((name, stamp))
    return stamps, sorted(ready)


def read_source(settings: InboxSettings, name: str, stamp: SourceStamp) -> bytes:
    with open_asset(settings.inbox, name, expected_inode=stamp.identity) as (
        stream,
        info,
    ):
        stamp.check(info)
        data = stream.read(stamp.size + 1)
        stamp.check(os.fstat(stream.fileno()))
        if len(data) != stamp.size:
            raise InboxError("Source changed during read")
        return data


def _hash_stream(stream, *, size: int | None = None, destination=None) -> str:
    hasher = hashlib.sha256()
    remaining = size
    while True:
        check_io_cancelled()
        read_size = (
            STREAM_CHUNK_BYTES
            if remaining is None
            else min(STREAM_CHUNK_BYTES, remaining + 1)
        )
        block = stream.read(read_size)
        if not block:
            break
        if remaining is not None:
            remaining -= len(block)
            if remaining < 0:
                raise InboxError("File grew during read")
        hasher.update(block)
        if destination is not None:
            destination.write(block)
    if remaining:
        raise InboxError("File shrank during read")
    return hasher.hexdigest()


def _check_digest(stream, digest: str, *, size: int | None = None, destination=None):
    if _hash_stream(stream, size=size, destination=destination) != digest:
        raise InboxError("Stored bytes do not match")


@contextmanager
def pinned_video_source(settings: InboxSettings, name: str, stamp: SourceStamp):
    if relative_parts(name) != (name,) or Path(name).suffix.lower() != ".mp4":
        raise InboxError("Expected an inbox MP4")
    path = settings.inbox.path / name
    # Windows shares only read access. FFmpeg can read this path while this
    # handle prevents the pathname or any of its parents from being replaced.
    with open_asset(settings.inbox, name, expected_inode=stamp.identity) as (
        stream,
        info,
    ):
        stamp.check(info, max_bytes=MAX_LOCAL_VIDEO_BYTES)
        yield path, stream
        stamp.check(os.fstat(stream.fileno()), max_bytes=MAX_LOCAL_VIDEO_BYTES)
        stamp.check(path.lstat(), max_bytes=MAX_LOCAL_VIDEO_BYTES)


def hash_video_source(stream, stamp: SourceStamp) -> str:
    stamp.check(os.fstat(stream.fileno()), max_bytes=MAX_LOCAL_VIDEO_BYTES)
    stream.seek(0)
    digest = _hash_stream(stream, size=stamp.size)
    stamp.check(os.fstat(stream.fileno()), max_bytes=MAX_LOCAL_VIDEO_BYTES)
    return digest


def verify_source(settings: InboxSettings, name: str, stamp: SourceStamp, digest: str):
    with open_asset(settings.inbox, name, expected_inode=stamp.identity) as (
        stream,
        info,
    ):
        limit = _source_limit(name)
        stamp.check(info, max_bytes=limit)
        _check_digest(stream, digest, size=stamp.size)
        stamp.check(os.fstat(stream.fileno()), max_bytes=limit)


def verify_managed(workspace_root: Path, library_id: UUID, digest: str, mime_type: str):
    media_root = docs_media_root(workspace_root)
    root = StorageRoot("album-media", "", str(media_root), external=False)
    variants = (
        ("original", "thumb")
        if mime_type == "video/mp4"
        else ("original", "thumb", "preview")
    )
    for variant in variants:
        target = album_media_path(workspace_root, library_id, digest, variant)
        with open_asset(root, target.relative_to(media_root).as_posix()) as (
            stream,
            info,
        ):
            if info.st_size <= 0:
                raise AlbumMediaError("Missing usable derivative")
            if variant == "original":
                _check_digest(stream, digest)


def archive_source(
    archive: StorageRoot, relative: str, digest: str, data: bytes, library_id: UUID
):
    with io.BytesIO(data) as source:
        _archive_stream(archive, relative, digest, source, len(data), library_id.hex)


def archive_video_source(
    archive: StorageRoot, relative: str, digest: str, stream, stamp: SourceStamp
):
    stamp.check(os.fstat(stream.fileno()), max_bytes=MAX_LOCAL_VIDEO_BYTES)
    stream.seek(0)
    _archive_stream(archive, relative, digest, stream, stamp.size)
    stamp.check(os.fstat(stream.fileno()), max_bytes=MAX_LOCAL_VIDEO_BYTES)


def _archive_stream(
    archive: StorageRoot, relative: str, digest: str, source, size: int, stage_key=None
):
    parts = relative_parts(relative)
    date, source_sha, _ = parts
    if source_sha != digest:
        raise InboxError("Invalid archive receipt")
    for directory in (date, f"{date}/{digest}"):
        make_asset_directory(archive, directory)
        with pinned_parent(archive, directory) as (fd, _, _):
            if fd is not None:
                os.fsync(fd)
    try:
        with open_asset(archive, relative) as (stream, info):
            if info.st_size != size:
                raise InboxError("Archive size does not match")
            _check_digest(stream, digest, size=size)
    except FileNotFoundError:
        # Image registration holds the library lock and can recover its old stage.
        # Video archival runs before that lock, so concurrent workers own unique stages.
        stage = f"{date}/{digest}/.album-import-{stage_key or uuid4().hex}"
        if stage_key is not None:
            remove_asset(archive, stage)
        stage_identity = None
        try:
            with open_asset(
                archive, stage, flags=os.O_WRONLY | os.O_CREAT | os.O_EXCL
            ) as (stream, info):
                stage_identity = _identity(info)
                _check_digest(source, digest, size=size, destination=stream)
                stream.flush()
                os.fsync(stream.fileno())
            with open_asset(archive, stage, expected_inode=stage_identity) as (
                stream,
                _,
            ):
                _check_digest(stream, digest, size=size)
            try:
                publish_asset(archive, stage, relative, stage_identity)
            except FileExistsError:
                pass
        finally:
            if stage_identity is not None:
                remove_asset(archive, stage, expected_inode=stage_identity)
        with open_asset(archive, relative) as (stream, _):
            _check_digest(stream, digest, size=size)
    with pinned_parent(archive, relative) as (fd, _, _):
        if fd is not None:
            os.fsync(fd)


def retire_source(settings, workspace_root, name, stamp, relative, digest):
    settings.require_current(workspace_root)
    # Keep the verified archive open until the source removal finishes.
    with open_asset(settings.archive, relative) as (archive, archive_info):
        limit = _source_limit(name)
        archive_stamp = SourceStamp.from_stat(archive_info, max_bytes=limit)
        _check_digest(archive, digest, size=stamp.size)

        def verify(stream, info):
            stamp.check(info, max_bytes=limit)
            if stream is not None:
                _check_digest(stream, digest, size=stamp.size)
                settings.require_current(workspace_root)
                archive_stamp.check(os.fstat(archive.fileno()), max_bytes=limit)
                archive_stamp.check(
                    (settings.archive.path / relative).lstat(), max_bytes=limit
                )

        remove_verified_asset(settings.inbox, name, verify)
