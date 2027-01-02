"""Local-only Google Takeout (Google Photos) importer for Docs albums.

Preserves original media and sidecar JSON bytes inside a local-only,
sync-excluded archive root, matches Takeout sidecars conservatively
(including duplicate-index position swaps like `sample(1).jpg` with
`sample.jpg.supplemental-metadata(1).json`), and registers verified
metadata into existing Docs album tables without touching source files
or shared/public media roots.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from ..memory.models import (
    DocsAlbumAsset,
    DocsAlbumImport,
    DocsAlbumItem,
    DocsLibrary,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
)
from .docs_acl import can_write_node
from .docs_album_import import PHOTO_ROOT_KEY, _camera_album, _personal_library, _photo_root
from .docs_album_inbox import SUFFIXES, TEMP_SUFFIXES, _archive_stream
from .docs_album_media import (
    AlbumMediaError,
    PreparedAlbumMedia,
    prepare_album_media,
)
from .docs_album_records import get_or_create_album_asset
from .docs_graph_service import DocsGraphService
from .storage_roots import StorageError, StorageRoot, assert_no_links, is_link

logger = logging.getLogger(__name__)

LOCAL_ONLY_MARKER = ".aoitalk-local-only.json"
NOSYNC_MARKER = ".nosync"
MANIFEST_FILENAME = "takeout-manifest.jsonl"

FORBIDDEN_SYNC_MARKERS = (
    ".hf-sync",
    "hf_manifest.json",
    ".public-media",
    ".aoitalk-cloud-sync",
)
FORBIDDEN_PATH_PARTS = frozenset(
    {
        "onedrive",
        "google drive",
        "my drive",
        "dropbox",
        "iclouddrive",
        "icloud drive",
    }
)
KNOWN_SHARED_MEDIA_ROOTS = (Path(r"F:\AoiTalk\Media"),)

DUP_INDEX_RE = re.compile(r"^(.*)\((\d+)\)$")
# Matches Google Takeout supplemental metadata variants, including truncated forms
# such as `.supplemental-metad.json` or duplicate index at the end `(1).json`.
SUPPLEMENTAL_RE = re.compile(
    r"^(?P<media>.+?)\.supplemental-[a-z0-9-]*(?:\((?P<idx>\d+)\))?\.json$",
    re.IGNORECASE,
)
LEGACY_JSON_RE = re.compile(
    r"^(?P<media>.+?)(?:\((?P<idx>\d+)\))?\.json$",
    re.IGNORECASE,
)
YEAR_FOLDER_RE = re.compile(r"^(?:Photos from \d{4}|\d{4}年(?:の写真)?)$", re.IGNORECASE)


class TakeoutIsolationError(ValueError):
    """Target directory violates local-only / sync-exclusion requirements."""


@dataclass(frozen=True)
class TakeoutGeo:
    latitude: float | None
    longitude: float | None
    source: str  # "exif" | "takeout_geoData" | "takeout_geoDataExif" | "missing_zero" | "none"


@dataclass(frozen=True)
class TakeoutSidecarData:
    title: str | None
    description: str | None
    favorite: bool
    captured_at: datetime | None
    utc_offset_minutes: int | None
    geo: TakeoutGeo
    raw_photo_taken_timestamp: int | None


@dataclass(frozen=True)
class SidecarMatch:
    status: str  # "matched" | "missing" | "deferred"
    sidecar_path: Path | None = None
    rule: str | None = None
    reason: str | None = None
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True)
class TakeoutImportRecord:
    source_path: str
    source_filename: str
    source_sha256: str | None
    sidecar_path: str | None
    sidecar_filename: str | None
    sidecar_sha256: str | None
    sidecar_match_rule: str | None
    archive_relative_path: str | None
    sidecar_archive_path: str | None
    managed_sha256: str | None
    item_id: str | None
    asset_id: str | None
    node_id: str | None
    album_title: str | None
    captured_at: str | None
    utc_offset_minutes: int | None
    time_source: str | None
    latitude: float | None
    longitude: float | None
    geo_source: str | None
    favorite: bool
    status: str  # "registered" | "duplicate" | "deferred" | "invalid"
    defer_reason: str | None = None


@dataclass
class TakeoutImportReport:
    records: list[TakeoutImportRecord] = field(default_factory=list)
    registered: int = 0
    duplicates: int = 0
    deferred: int = 0
    invalid: int = 0
    manifest_path: str | None = None


def _paths_overlap(left: Path, right: Path) -> bool:
    if left.is_relative_to(right) or right.is_relative_to(left):
        return True
    if left.exists() and right.exists():
        try:
            if left.samefile(right):
                return True
        except OSError:
            pass
    for a, b in ((left, right), (right, left)):
        if not a.exists():
            continue
        for parent in b.parents:
            if parent.exists():
                try:
                    if parent.samefile(a):
                        return True
                except OSError:
                    continue
    return False


def _check_directory_safe(path: Path, label: str, *, allow_missing: bool = False) -> Path:
    if (
        not path.is_absolute()
        or path == Path(path.anchor)
        or ".." in path.parts
        or str(path).startswith(("\\\\?\\", "\\\\.\\"))
    ):
        raise TakeoutIsolationError(f"{label} must be an absolute non-root directory")
    try:
        resolved = assert_no_links(path, allow_missing=allow_missing)
    except (OSError, StorageError) as exc:
        raise TakeoutIsolationError(f"{label} contains a link or reparse point") from exc
    if resolved.exists() and not resolved.is_dir():
        raise TakeoutIsolationError(f"{label} must be a directory")
    for part in resolved.parts:
        if part.strip().lower() in FORBIDDEN_PATH_PARTS:
            raise TakeoutIsolationError(f"{label} is inside a cloud-synced folder: {part}")
    for marker in FORBIDDEN_SYNC_MARKERS:
        if (resolved / marker).exists():
            raise TakeoutIsolationError(
                f"{label} contains forbidden cloud/public sync marker: {marker}"
            )
    return resolved


def validate_local_only_isolation(
    *,
    takeout_root: Path,
    archive_root: Path,
    media_root: Path,
    shared_media_root: Path | None = None,
) -> tuple[Path, Path, Path]:
    """Validate strict separation between local-only personal media and shared/cloud roots."""
    takeout = _check_directory_safe(takeout_root, "takeout_root")
    archive = _check_directory_safe(archive_root, "archive_root", allow_missing=True)
    media = _check_directory_safe(media_root, "media_root", allow_missing=True)

    for label, candidate in (
        ("archive_root", archive),
        ("media_root", media),
        ("takeout_root", takeout),
    ):
        for known in KNOWN_SHARED_MEDIA_ROOTS:
            if _paths_overlap(candidate, known):
                raise TakeoutIsolationError(
                    f"{label} overlaps with public/gated shared media root: {known}"
                )

    env_shared = os.environ.get("AOITALK_DOCS_MEDIA_ROOT", "").strip()
    forbidden_shared: list[Path] = []
    if shared_media_root is not None:
        forbidden_shared.append(_check_directory_safe(shared_media_root, "shared_media_root", allow_missing=True))
    if env_shared:
        env_path = Path(env_shared)
        if env_path.is_absolute():
            forbidden_shared.append(env_path)

    for shared in forbidden_shared:
        for label, candidate in (
            ("takeout_root", takeout),
            ("archive_root", archive),
            ("media_root", media),
        ):
            if _paths_overlap(candidate, shared):
                raise TakeoutIsolationError(
                    f"{label} overlaps with AOITALK_DOCS_MEDIA_ROOT / shared media root"
                )

    pairs = (
        ("takeout_root", takeout, "archive_root", archive),
        ("takeout_root", takeout, "media_root", media),
        ("archive_root", archive, "media_root", media),
    )
    for left_name, left, right_name, right in pairs:
        if _paths_overlap(left, right):
            raise TakeoutIsolationError(f"{left_name} overlaps with {right_name}")

    return takeout, archive, media


def ensure_local_only_markers(root: Path, *, role: str) -> None:
    """Create explicit local-only and sync-exclusion markers in a private root."""
    root.mkdir(parents=True, exist_ok=True)
    _check_directory_safe(root, role)
    marker_path = root / LOCAL_ONLY_MARKER
    payload = {
        "schema": "aoitalk.local_only_media.v1",
        "role": role,
        "sync_excluded": True,
        "cloud_backup_excluded": True,
        "public_hf_allowed": False,
    }
    marker_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    nosync_path = root / NOSYNC_MARKER
    if not nosync_path.exists():
        nosync_path.write_text("local-only personal photo storage\n", encoding="utf-8")


def _split_media_name(filename: str) -> tuple[str, int | None, str]:
    """Split `sample(1).jpg` -> `('sample', 1, '.jpg')`."""
    p = Path(filename)
    ext = p.suffix.lower()
    stem = p.stem
    match = DUP_INDEX_RE.match(stem)
    if match:
        return match.group(1), int(match.group(2)), ext
    return stem, None, ext


def _parse_sidecar_name(sidecar_name: str) -> tuple[str, int | None, str, str] | None:
    """Return `(base_stem_lower, effective_dup_index, ext_lower, rule)` or None.

    Returns None when the filename is not a Takeout sidecar or has conflicting
    duplicate indices in both the media name and the sidecar suffix.
    """
    sup = SUPPLEMENTAL_RE.match(sidecar_name)
    if sup:
        media_part = sup.group("media")
        sidecar_idx = int(sup.group("idx")) if sup.group("idx") is not None else None
        base, media_idx, ext = _split_media_name(media_part)
        if not ext:
            return None
        if media_idx is not None and sidecar_idx is not None:
            return None  # Ambiguous double index
        if sidecar_idx is not None:
            return base.casefold(), sidecar_idx, ext, "supplemental_swapped_index"
        if media_idx is not None:
            return base.casefold(), media_idx, ext, "supplemental_exact"
        return base.casefold(), None, ext, "supplemental_exact"

    leg = LEGACY_JSON_RE.match(sidecar_name)
    if leg:
        media_part = leg.group("media")
        sidecar_idx = int(leg.group("idx")) if leg.group("idx") is not None else None
        base, media_idx, ext = _split_media_name(media_part)
        if not ext or ext not in SUFFIXES:
            return None
        if media_idx is not None and sidecar_idx is not None:
            return None
        if sidecar_idx is not None:
            return base.casefold(), sidecar_idx, ext, "legacy_swapped_index"
        return base.casefold(), media_idx, ext, "legacy_exact"

    return None


def _title_matches_media(title: str | None, media_name: str) -> bool:
    """Verify optional JSON `title` does not point to a different file."""
    if not title:
        return True
    cleaned = title.strip()
    if not cleaned:
        return True
    if cleaned.casefold() == media_name.casefold():
        return True
    base, dup_idx, ext = _split_media_name(media_name)
    if dup_idx is not None and cleaned.casefold() == f"{base}{ext}".casefold():
        return True
    # Google Takeout truncates long titles (~46-51 chars). Only accept prefix
    # match when the title is long enough to plausibly be truncated.
    t_stem, _, t_ext = _split_media_name(cleaned)
    if len(cleaned) >= 40 and t_ext == ext and base.casefold().startswith(t_stem.casefold()):
        return True
    return False


def match_takeout_sidecars(directory: Path, media_names: list[str]) -> dict[str, SidecarMatch]:
    """Match media files in a single directory to Takeout sidecar JSON files.

    Guarantees fail-closed matching:
    - Exact key match on `(base_stem, effective_dup_index, ext)`.
    - Supports swapped duplicate indices (`sample(1).jpg` <-> `sample.jpg.supplemental-metadata(1).json`).
    - Defers if multiple sidecars match the same media file.
    - Defers if a single sidecar is claimed by multiple media files.
    - Defers if sidecar JSON is invalid or its `title` clearly names a different file.
    """
    json_files = sorted(
        entry.name
        for entry in os.scandir(directory)
        if entry.is_file(follow_symlinks=False)
        and entry.name.lower().endswith(".json")
        and entry.name.lower() != "metadata.json"
        and not entry.name.startswith(".")
    )

    by_key: dict[tuple[str, int | None, str], list[tuple[str, str]]] = {}
    for jname in json_files:
        parsed = _parse_sidecar_name(jname)
        if parsed is None:
            continue
        base_cf, eff_idx, ext, rule = parsed
        by_key.setdefault((base_cf, eff_idx, ext), []).append((jname, rule))

    provisional: dict[str, SidecarMatch] = {}
    claimed_by: dict[str, list[str]] = {}

    for name in sorted(media_names):
        base, dup_idx, ext = _split_media_name(name)
        key = (base.casefold(), dup_idx, ext)
        candidates = by_key.get(key, [])
        if not candidates:
            provisional[name] = SidecarMatch(status="missing")
            continue
        if len(candidates) > 1:
            provisional[name] = SidecarMatch(
                status="deferred",
                reason="conflicting_sidecar_candidates",
                candidates=tuple(sorted(c[0] for c in candidates)),
            )
            continue

        jname, rule = candidates[0]
        sidecar_path = directory / jname
        try:
            raw_bytes = sidecar_path.read_bytes()
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            provisional[name] = SidecarMatch(
                status="deferred",
                sidecar_path=sidecar_path,
                rule=rule,
                reason="invalid_sidecar_json",
            )
            continue

        if not isinstance(payload, dict):
            provisional[name] = SidecarMatch(
                status="deferred",
                sidecar_path=sidecar_path,
                rule=rule,
                reason="invalid_sidecar_json",
            )
            continue

        title = payload.get("title")
        if title is not None and not isinstance(title, str):
            provisional[name] = SidecarMatch(
                status="deferred",
                sidecar_path=sidecar_path,
                rule=rule,
                reason="invalid_sidecar_json",
            )
            continue

        if not _title_matches_media(title, name):
            provisional[name] = SidecarMatch(
                status="deferred",
                sidecar_path=sidecar_path,
                rule=rule,
                reason="sidecar_title_mismatch",
            )
            continue

        provisional[name] = SidecarMatch(
            status="matched",
            sidecar_path=sidecar_path,
            rule=rule,
        )
        claimed_by.setdefault(jname, []).append(name)

    # Ensure 1-to-1 exclusivity: if one sidecar matched multiple media files, defer all of them.
    for jname, owners in claimed_by.items():
        if len(owners) > 1:
            for owner in owners:
                prev = provisional[owner]
                provisional[owner] = SidecarMatch(
                    status="deferred",
                    sidecar_path=prev.sidecar_path,
                    rule=prev.rule,
                    reason="sidecar_claimed_by_multiple_media",
                    candidates=tuple(sorted(owners)),
                )

    return provisional


def _parse_geo_block(block: Any) -> tuple[float | None, float | None, bool]:
    """Return `(lat, lon, saw_zero_coords)`."""
    if not isinstance(block, dict):
        return None, None, False
    lat_raw = block.get("latitude")
    lon_raw = block.get("longitude")
    if lat_raw is None or lon_raw is None:
        return None, None, False
    try:
        lat = float(lat_raw)
        lon = float(lon_raw)
    except (TypeError, ValueError):
        return None, None, False
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None, None, False
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None, False
    if abs(lat) < 1e-9 and abs(lon) < 1e-9:
        return None, None, True
    return lat, lon, False


def parse_takeout_metadata(raw_bytes: bytes) -> TakeoutSidecarData:
    """Parse a Google Takeout photo/video sidecar JSON."""
    payload = json.loads(raw_bytes.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Takeout sidecar must be a JSON object")

    title_raw = payload.get("title")
    title = title_raw.strip() if isinstance(title_raw, str) and title_raw.strip() else None

    desc_raw = payload.get("description")
    description = desc_raw.strip() if isinstance(desc_raw, str) and desc_raw.strip() else None

    favorite = bool(payload.get("favorited") is True)

    captured_at: datetime | None = None
    utc_offset_minutes: int | None = None
    raw_ts: int | None = None
    taken = payload.get("photoTakenTime")
    if isinstance(taken, dict) and taken.get("timestamp") is not None:
        try:
            raw_ts = int(str(taken["timestamp"]).strip())
            captured_at = datetime.fromtimestamp(raw_ts, UTC).replace(tzinfo=None)
            utc_offset_minutes = 0
        except (TypeError, ValueError, OSError, OverflowError):
            captured_at = None
            utc_offset_minutes = None
            raw_ts = None

    geo_data = _parse_geo_block(payload.get("geoData"))
    geo_exif = _parse_geo_block(payload.get("geoDataExif"))
    if geo_data[0] is not None and geo_data[1] is not None:
        geo = TakeoutGeo(geo_data[0], geo_data[1], "takeout_geoData")
    elif geo_exif[0] is not None and geo_exif[1] is not None:
        geo = TakeoutGeo(geo_exif[0], geo_exif[1], "takeout_geoDataExif")
    elif geo_data[2] or geo_exif[2]:
        geo = TakeoutGeo(None, None, "missing_zero")
    else:
        geo = TakeoutGeo(None, None, "none")

    return TakeoutSidecarData(
        title=title,
        description=description,
        favorite=favorite,
        captured_at=captured_at,
        utc_offset_minutes=utc_offset_minutes,
        geo=geo,
        raw_photo_taken_timestamp=raw_ts,
    )


def _merge_metadata(
    prepared: PreparedAlbumMedia, sidecar: TakeoutSidecarData | None
) -> tuple[PreparedAlbumMedia, str, str]:
    """Merge EXIF-derived PreparedAlbumMedia with Takeout sidecar data.

    Returns `(merged_prepared, time_source, geo_source)`.
    """
    captured_at = prepared.captured_at
    utc_offset = prepared.utc_offset_minutes
    if captured_at is not None:
        time_source = "exif"
    elif sidecar is not None and sidecar.captured_at is not None:
        captured_at = sidecar.captured_at
        utc_offset = sidecar.utc_offset_minutes
        time_source = "takeout_photoTakenTime"
    else:
        time_source = "unknown"

    lat = prepared.latitude
    lon = prepared.longitude
    if lat is not None and lon is not None and not (abs(lat) < 1e-9 and abs(lon) < 1e-9):
        geo_source = "exif"
    elif sidecar is not None:
        lat = sidecar.geo.latitude
        lon = sidecar.geo.longitude
        geo_source = sidecar.geo.source
    else:
        lat = lon = None
        geo_source = "none"

    merged = replace(
        prepared,
        captured_at=captured_at,
        utc_offset_minutes=utc_offset,
        latitude=lat,
        longitude=lon,
    )
    return merged, time_source, geo_source


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_verified_archive_file(
    archive_root: Path, relative: str, expected_sha256: str, data: bytes
) -> Path:
    """Write immutable bytes under archive_root and verify SHA-256."""
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts:
        raise TakeoutIsolationError(f"Invalid archive relative path: {relative}")
    target = archive_root / rel
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    assert_no_links(parent)
    if target.exists():
        existing_sha = _sha256_bytes(target.read_bytes())
        if existing_sha != expected_sha256:
            raise TakeoutIsolationError(
                f"Existing archive file hash mismatch: {relative}"
            )
        return target
    tmp = parent / f".takeout-tmp-{os.getpid()}-{expected_sha256[:12]}"
    try:
        with tmp.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if _sha256_bytes(tmp.read_bytes()) != expected_sha256:
            raise TakeoutIsolationError("Staged archive file hash mismatch")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return target


async def _get_or_create_takeout_album(
    session,
    workspace_root: Path,
    library: DocsLibrary,
    owner_id: UUID,
    album_title: str,
) -> KnowledgeNode:
    tag = await session.scalar(
        select(KnowledgeSupertag).where(
            KnowledgeSupertag.docs_library_id == library.id,
            KnowledgeSupertag.system_key == "album",
        )
    )
    if tag is None:
        raise TakeoutIsolationError("Album supertag is unavailable")
    key_hash = hashlib.sha256(album_title.encode("utf-8")).hexdigest()[:24]
    album_key = f"docs_album_takeout:{key_hash}"
    existing = await session.scalar(
        select(KnowledgeNode).where(
            KnowledgeNode.docs_library_id == library.id,
            KnowledgeNode.system_key == album_key,
        )
    )
    if (
        existing is not None
        and not existing.archived_at
        and existing.project_id is None
        and await can_write_node(session, existing, owner_id, library=library)
    ):
        return existing

    graph = DocsGraphService(session, workspace_root=workspace_root)
    parent = await _photo_root(session, graph, library, owner_id)
    node = await graph.create_node(
        docs_library_id=library.id,
        user_id=owner_id,
        parent=parent,
        node_type="page",
        title=album_title,
        system_key=album_key,
    )
    await graph.add_tag(node=node, tag=tag, user_id=owner_id)
    return node


def _album_title_for_dir(takeout_root: Path, current_dir: Path) -> str | None:
    if current_dir == takeout_root:
        return None
    name = current_dir.name.strip()
    if not name or YEAR_FOLDER_RE.match(name):
        return None
    return name[:200]


class DocsAlbumTakeoutImporter:
    """Local-only, idempotent importer for extracted Google Takeout directories."""

    def __init__(
        self,
        get_session,
        *,
        owner_id: UUID,
        takeout_root: Path,
        archive_root: Path,
        media_root: Path,
        shared_media_root: Path | None = None,
        webp_quality: int = 78,
        webp_max_edge: int = 2560,
    ):
        self.get_session = get_session
        self.owner_id = owner_id
        self.takeout_root = takeout_root
        self.archive_root = archive_root
        self.media_root = media_root
        self.shared_media_root = shared_media_root
        self.webp_quality = webp_quality
        self.webp_max_edge = webp_max_edge

    async def import_directory(self) -> TakeoutImportReport:
        takeout, archive, media = validate_local_only_isolation(
            takeout_root=self.takeout_root,
            archive_root=self.archive_root,
            media_root=self.media_root,
            shared_media_root=self.shared_media_root,
        )
        ensure_local_only_markers(archive, role="takeout_archive_local_only")
        ensure_local_only_markers(media, role="takeout_media_local_only")

        archive_store = StorageRoot("takeout-archive", "", str(archive), external=False)
        report = TakeoutImportReport()

        directories: list[Path] = []
        for dirpath, dirnames, _ in os.walk(takeout, followlinks=False):
            current = Path(dirpath)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".") and not is_link((current / d).lstat())
            )
            directories.append(current)

        for current_dir in sorted(directories):
            media_names = sorted(
                entry.name
                for entry in os.scandir(current_dir)
                if entry.is_file(follow_symlinks=False)
                and not entry.name.startswith((".", "~"))
                and Path(entry.name).suffix.lower() in SUFFIXES
                and Path(Path(entry.name).stem).suffix.lower() not in TEMP_SUFFIXES
            )
            if not media_names:
                continue

            sidecar_matches = match_takeout_sidecars(current_dir, media_names)
            album_title = _album_title_for_dir(takeout, current_dir)

            for name in media_names:
                source_path = current_dir / name
                match = sidecar_matches[name]
                record = await self._import_one(
                    source_path=source_path,
                    match=match,
                    album_title=album_title,
                    archive_store=archive_store,
                    media_root=media,
                )
                report.records.append(record)
                if record.status == "registered":
                    report.registered += 1
                elif record.status == "duplicate":
                    report.duplicates += 1
                elif record.status == "deferred":
                    report.deferred += 1
                else:
                    report.invalid += 1

        manifest_path = archive / MANIFEST_FILENAME
        with manifest_path.open("a", encoding="utf-8") as stream:
            for rec in report.records:
                stream.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")
        report.manifest_path = str(manifest_path)
        return report

    async def _import_one(
        self,
        *,
        source_path: Path,
        match: SidecarMatch,
        album_title: str | None,
        archive_store: StorageRoot,
        media_root: Path,
    ) -> TakeoutImportRecord:
        import io

        if match.status == "deferred":
            data = source_path.read_bytes()
            return TakeoutImportRecord(
                source_path=str(source_path),
                source_filename=source_path.name,
                source_sha256=_sha256_bytes(data),
                sidecar_path=str(match.sidecar_path) if match.sidecar_path else None,
                sidecar_filename=match.sidecar_path.name if match.sidecar_path else None,
                sidecar_sha256=None,
                sidecar_match_rule=match.rule,
                archive_relative_path=None,
                sidecar_archive_path=None,
                managed_sha256=None,
                item_id=None,
                asset_id=None,
                node_id=None,
                album_title=album_title,
                captured_at=None,
                utc_offset_minutes=None,
                time_source=None,
                latitude=None,
                longitude=None,
                geo_source=None,
                favorite=False,
                status="deferred",
                defer_reason=match.reason,
            )

        data = source_path.read_bytes()
        source_sha = _sha256_bytes(data)

        sidecar_bytes: bytes | None = None
        sidecar_sha: str | None = None
        sidecar_data: TakeoutSidecarData | None = None
        if match.status == "matched" and match.sidecar_path is not None:
            sidecar_bytes = match.sidecar_path.read_bytes()
            sidecar_sha = _sha256_bytes(sidecar_bytes)
            sidecar_data = parse_takeout_metadata(sidecar_bytes)

        async with await self.get_session() as session, session.begin():
            library = await _personal_library(session, self.owner_id, lock=True)
            receipt = await session.get(DocsAlbumImport, (library.id, source_sha))
            if receipt is not None:
                item = await session.get(DocsAlbumItem, receipt.item_id)
                asset = (
                    await session.get(DocsAlbumAsset, item.asset_id) if item else None
                )
                return TakeoutImportRecord(
                    source_path=str(source_path),
                    source_filename=source_path.name,
                    source_sha256=source_sha,
                    sidecar_path=str(match.sidecar_path) if match.sidecar_path else None,
                    sidecar_filename=match.sidecar_path.name if match.sidecar_path else None,
                    sidecar_sha256=sidecar_sha,
                    sidecar_match_rule=match.rule,
                    archive_relative_path=receipt.archive_relative_path,
                    sidecar_archive_path=None,
                    managed_sha256=receipt.managed_sha256,
                    item_id=str(receipt.item_id),
                    asset_id=str(asset.id) if asset else None,
                    node_id=str(item.node_id) if item else None,
                    album_title=album_title,
                    captured_at=(
                        receipt.captured_at.isoformat() if receipt.captured_at else None
                    ),
                    utc_offset_minutes=receipt.utc_offset_minutes,
                    time_source="existing_receipt",
                    latitude=receipt.latitude,
                    longitude=receipt.longitude,
                    geo_source="existing_receipt",
                    favorite=bool(item.favorite) if item else False,
                    status="duplicate",
                )

            try:
                prepared = prepare_album_media(
                    media_root,
                    library.id,
                    data,
                    webp=(self.webp_quality, self.webp_max_edge),
                )
            except AlbumMediaError as exc:
                return TakeoutImportRecord(
                    source_path=str(source_path),
                    source_filename=source_path.name,
                    source_sha256=source_sha,
                    sidecar_path=str(match.sidecar_path) if match.sidecar_path else None,
                    sidecar_filename=match.sidecar_path.name if match.sidecar_path else None,
                    sidecar_sha256=sidecar_sha,
                    sidecar_match_rule=match.rule,
                    archive_relative_path=None,
                    sidecar_archive_path=None,
                    managed_sha256=None,
                    item_id=None,
                    asset_id=None,
                    node_id=None,
                    album_title=album_title,
                    captured_at=None,
                    utc_offset_minutes=None,
                    time_source=None,
                    latitude=None,
                    longitude=None,
                    geo_source=None,
                    favorite=False,
                    status="invalid",
                    defer_reason=str(exc),
                )

            merged, time_source, geo_source = _merge_metadata(prepared, sidecar_data)
            day_label = (
                merged.captured_at.date().isoformat()
                if merged.captured_at is not None
                else "undated"
            )
            archive_rel = f"{day_label}/{source_sha}/{source_path.name}"
            with io.BytesIO(data) as stream:
                _archive_stream(
                    archive_store, archive_rel, source_sha, stream, len(data), library.id.hex
                )

            sidecar_archive_rel: str | None = None
            if sidecar_bytes is not None and sidecar_sha is not None and match.sidecar_path is not None:
                sidecar_archive_rel = (
                    f"{day_label}/{source_sha}/sidecars/{match.sidecar_path.name}"
                )
                _write_verified_archive_file(
                    archive_store.path,
                    sidecar_archive_rel,
                    sidecar_sha,
                    sidecar_bytes,
                )

            if album_title:
                node = await _get_or_create_takeout_album(
                    session, media_root, library, self.owner_id, album_title
                )
            else:
                node = await _camera_album(session, media_root, library, self.owner_id)

            asset = await get_or_create_album_asset(session, library.id, merged)
            tags = ["カメラ", "Google Takeout"]
            filename = (
                f"{source_path.stem[:250]}.webp"
                if merged.mime_type == "image/webp" and merged.sha256 != source_sha
                else source_path.name
            )
            item = DocsAlbumItem(
                node_id=node.id,
                asset_id=asset.id,
                filename=filename,
                note=sidecar_data.description if sidecar_data else None,
                tags=tags,
                favorite=sidecar_data.favorite if sidecar_data else False,
                captured_at=merged.captured_at,
                utc_offset_minutes=merged.utc_offset_minutes,
            )
            session.add(item)
            await session.flush()

            receipt = DocsAlbumImport(
                docs_library_id=library.id,
                source_sha256=source_sha,
                managed_sha256=asset.sha256,
                item_id=item.id,
                original_filename=source_path.name,
                archive_relative_path=archive_rel,
                archive_verified_at=datetime.now(UTC).replace(tzinfo=None),
                captured_at=merged.captured_at,
                utc_offset_minutes=merged.utc_offset_minutes,
                latitude=merged.latitude,
                longitude=merged.longitude,
            )
            session.add(receipt)

            return TakeoutImportRecord(
                source_path=str(source_path),
                source_filename=source_path.name,
                source_sha256=source_sha,
                sidecar_path=str(match.sidecar_path) if match.sidecar_path else None,
                sidecar_filename=match.sidecar_path.name if match.sidecar_path else None,
                sidecar_sha256=sidecar_sha,
                sidecar_match_rule=match.rule,
                archive_relative_path=archive_rel,
                sidecar_archive_path=sidecar_archive_rel,
                managed_sha256=asset.sha256,
                item_id=str(item.id),
                asset_id=str(asset.id),
                node_id=str(node.id),
                album_title=album_title,
                captured_at=(
                    merged.captured_at.isoformat() if merged.captured_at else None
                ),
                utc_offset_minutes=merged.utc_offset_minutes,
                time_source=time_source,
                latitude=merged.latitude,
                longitude=merged.longitude,
                geo_source=geo_source,
                favorite=item.favorite,
                status="registered",
            )
