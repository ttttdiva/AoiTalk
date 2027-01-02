"""Match a character reference library to existing characters and register portraits.

The library holds one folder per character (work folders such as a game title
contain one folder per character). Matching never creates characters: it only
pairs existing rows with folders by name, slug or a full-name alias. Images are
normalized to PNG and stored in the owner-scoped portrait store from
``character_picker_icons`` so that clients only see opaque URLs.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from uuid import UUID

from .character_picker_icons import PORTRAITS, owner_image_path

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
SKIPPED_FOLDERS = {"_管理", ".runtime"}
# Folders that group characters of one work rather than being a character.
WORK_FOLDERS = {"魔法少女ノ魔女裁判", "病能探偵"}
# Fit inside this box; full-body art is tall, the page shows it at most ~30rem high.
MAX_SIZE = (1024, 1536)
# "琴葉茜_U1" is the same person as "琴葉茜"; only a separated suffix counts.
_VARIANT_SUFFIX = re.compile(r"(?:[_\s]+|[(（])u1[)）]?$", re.IGNORECASE)


def normalize_name(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").strip()
    text = _VARIANT_SUFFIX.sub("", text)
    return re.sub(r"[\s・_\-]+", "", text).casefold()


@dataclass(frozen=True)
class Folder:
    name: str
    path: Path
    work: str | None = None

    @property
    def label(self) -> str:
        return f"{self.work}/{self.name}" if self.work else self.name


@dataclass
class Match:
    character_id: str
    slug: str
    name: str
    status: str  # matched / unmatched / ambiguous / no_image
    folder: str = ""
    image: str = ""
    reason: str = ""
    candidates: list[str] = field(default_factory=list)
    image_path: Path | None = None

    def report(self) -> dict[str, Any]:
        return {
            "slug": self.slug, "name": self.name, "status": self.status, "folder": self.folder,
            "image": self.image, "reason": self.reason, "candidates": self.candidates,
        }


def library_folders(root: Path) -> list[Folder]:
    folders: list[Folder] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name in SKIPPED_FOLDERS or entry.name.startswith("."):
            continue
        if entry.name in WORK_FOLDERS:
            folders.extend(
                Folder(child.name, child, entry.name)
                for child in sorted(entry.iterdir(), key=lambda p: p.name)
                if child.is_dir() and not child.name.startswith(("_", "."))
            )
        else:
            folders.append(Folder(entry.name, entry))
    return folders


def _images(folder: Path) -> list[Path]:
    return sorted(
        (p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES),
        key=lambda p: (len(p.relative_to(folder).parts), str(p.relative_to(folder))),
    )


def choose_image(folder: Path) -> tuple[Path | None, str]:
    """Pick one representative full-body image and say why."""
    images = _images(folder)
    rules: list[tuple[Callable[[Path], bool], str]] = [
        (lambda p: p.name == "全身_01.png", "全身_01.png（指定の優先画像）"),
        (lambda p: p.stem == "00_全身立ち絵", "全身立ち絵（表情差分のうち基本の全身）"),
        (lambda p: p.stem == "全身", "全身（公式由来の全身画像）"),
        (lambda p: "FULL_BODY" in p.stem and p.stem.startswith("公式衣装"), "公式衣装の全身画像（名前順で最初）"),
        (lambda p: "FULL_BODY" in p.stem, "全身画像（名前順で最初）"),
        (lambda p: "全身" in p.stem, "名前に「全身」を含む画像"),
        (lambda p: "01_公式配布イラスト" in p.parts, "公式配布イラスト（名前順で最初）"),
    ]
    for test, reason in rules:
        for image in images:
            if test(image):
                return image, reason
    return None, "画像なし"


def match_characters(characters: Iterable[dict[str, Any]], folders: list[Folder]) -> tuple[list[Match], list[str]]:
    """Return per-character results and the labels of folders no character used."""
    by_key: dict[str, list[Folder]] = {}
    for folder in folders:
        by_key.setdefault(normalize_name(folder.name), []).append(folder)
    used: set[str] = set()
    results: list[Match] = []
    for row in characters:
        base = Match(str(row["id"]), str(row.get("slug") or ""), str(row.get("name") or ""), "unmatched")
        found: list[Folder] = []
        for keys, how in (
            ([row.get("name")], "名前"),
            ([row.get("slug")], "識別名"),
            # Only full aliases that equal a folder name; short nicknames do not match folders.
            (list(row.get("recognition_aliases") or []), "別名"),
        ):
            found = []
            for key in keys:
                for folder in by_key.get(normalize_name(str(key or "")), []):
                    if folder not in found:
                        found.append(folder)
            if found:
                break
        if not found:
            results.append(base)
            continue
        if len(found) > 1:
            base.status = "ambiguous"
            base.candidates = [f.label for f in found]
            base.reason = f"{how}で複数のフォルダが一致"
            results.append(base)
            continue
        folder = found[0]
        used.add(folder.label)
        image, reason = choose_image(folder.path)
        base.folder = folder.label
        if image is None:
            base.status, base.reason = "no_image", f"{how}で一致・画像なし"
        else:
            base.status = "matched"
            base.image = str(image.relative_to(folder.path)).replace(os.sep, "/")
            base.reason = f"{how}で一致・{reason}"
            base.image_path = image
        results.append(base)
    unused = [folder.label for folder in folders if folder.label not in used]
    return results, unused


def normalize_png(source: Path) -> bytes:
    from PIL import Image, ImageOps

    with Image.open(source) as image:
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGBA")
        image.thumbnail(MAX_SIZE, Image.Resampling.LANCZOS)
        out = io.BytesIO()
        image.save(out, format="PNG", compress_level=6)
    data = out.getvalue()
    if len(data) > PORTRAITS.max_bytes:
        raise ValueError(f"portrait exceeds {PORTRAITS.max_bytes} bytes after normalization")
    return data


def store_portrait(store_root: Path, owner: UUID, data: bytes) -> str:
    revision = hashlib.sha256(data).hexdigest()
    target = store_root / owner_image_path(owner, revision)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or target.read_bytes() != data:
        partial = target.with_suffix(".partial")
        partial.write_bytes(data)
        os.replace(partial, target)
    return revision


async def apply_portraits(
    sessions: Callable[[], Any],
    owner: UUID,
    matches: list[Match],
    store_root: Path,
    *,
    normalize: Callable[[Path], bytes] = normalize_png,
) -> dict[str, Any]:
    """Store files, then merge ``{character_id: sha256}`` into the owner's row.

    Returns the previous row value so the caller can keep it for rollback.
    """
    from ..memory.models import AppConfigSetting

    staged: dict[str, str] = {}
    for item in matches:
        if item.status == "matched" and item.image_path is not None:
            staged[item.character_id] = store_portrait(store_root, owner, normalize(item.image_path))
    key = PORTRAITS.settings_key(owner)
    async with sessions() as db:
        async with db.begin():
            row = await db.get(AppConfigSetting, key)
            previous = dict(row.value) if row is not None and isinstance(row.value, dict) else {}
            merged = {**previous, **staged}
            if row is None:
                db.add(AppConfigSetting(key=key, value=merged))
            else:
                row.value = merged
    return {"key": key, "previous": previous, "applied": staged}


async def load_characters(db) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from ..models.ecc_models import Character

    rows = (await db.execute(select(Character).order_by(Character.slug))).scalars().all()
    return [
        {"id": row.id, "slug": row.slug, "name": row.name, "recognition_aliases": row.recognition_aliases or []}
        for row in rows
    ]
