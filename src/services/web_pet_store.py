"""One authenticated server-wide web pet, compatible with the Next.js AOIPET01 asset."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import struct
import tempfile
import threading
import zlib
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from PIL import Image

from src.runtime_paths import HOME_ROOT
from .storage_roots import assert_no_links

IMAGE_LIMIT = 12 * 1024 * 1024
MANIFEST_LIMIT = 16 * 1024
UPLOAD_LIMIT = IMAGE_LIMIT + 64 * 1024
_HEADER_LIMIT = MANIFEST_LIMIT + 1024
_PREFIX = struct.Struct(">8sI")
_MAGIC = b"AOIPET01"
_SIZE = (1536, 2288)
_PNG = b"\x89PNG\r\n\x1a\n"
_store_lock = threading.Lock()


class PetError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status


def _manifest(value: object) -> dict:
    if not isinstance(value, dict) or value.get("spriteVersionNumber") != 2:
        raise ValueError("invalid pet version")
    name = value.get("displayName")
    path = value.get("spritesheetPath")
    if not isinstance(name, str) or not name.strip() or len(name.encode("utf-16-le")) > 240:
        raise ValueError("invalid display name")
    if not isinstance(path, str):
        raise ValueError("missing sprite path")
    path = path.replace("\\", "/")
    if re.search(r"[:\x00-\x1f\x7f]", path) or any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError("invalid sprite path")
    # Only metadata; the submitted path is never passed to a filesystem API.
    path.encode("utf-8")
    description = value.get("description")
    return {
        "displayName": name.strip(),
        "description": description.encode("utf-16-le")[:2000].decode("utf-16-le", "ignore")
        if isinstance(description, str) else "",
        "spriteVersionNumber": 2,
        "spritesheetPath": path,
    }


def _check_png(data: bytes) -> None:
    if (not data.startswith(_PNG) or len(data) < 33 or data[8:16] != b"\x00\x00\x00\rIHDR"
            or struct.unpack_from(">II", data, 16) != _SIZE):
        raise ValueError("not PNG")
    offset = len(_PNG)
    while offset + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + length
        if end + 4 > len(data) or kind in (b"acTL", b"fcTL", b"fdAT"):
            raise ValueError("invalid or animated PNG")
        if zlib.crc32(memoryview(data)[offset + 4:end]) != struct.unpack_from(">I", data, end)[0]:
            raise ValueError("invalid PNG checksum")
        offset = end + 4
        if kind == b"IEND":
            if length or offset != len(data):
                raise ValueError("invalid PNG end")
            return
    raise ValueError("incomplete PNG")


def _normalize_image(data: bytes) -> bytes:
    if not 0 < len(data) <= IMAGE_LIMIT:
        raise PetError(413, "画像は12 MiB以下にしてください。")
    try:
        if data.startswith(_PNG):
            _check_png(data)
        elif (len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP"
              or int.from_bytes(data[4:8], "little") + 8 != len(data)
              or data[12:16] == b"VP8X" and data[20] & 2):
            raise ValueError("invalid or animated WebP")
        with Image.open(io.BytesIO(data), formats=("PNG", "WEBP")) as image:
            if image.size != _SIZE or getattr(image, "n_frames", 1) != 1:
                raise ValueError("wrong atlas")
            image.load()
            output = io.BytesIO()
            with image.convert("RGBA") as raster:
                raster.info.clear()
                raster.save(output, format="PNG")
    except (OSError, ValueError, SyntaxError, OverflowError, EOFError, struct.error, Image.DecompressionBombError) as exc:
        raise PetError(400, "1536×2288 pxの静止PNGまたはWebPを指定してください。") from exc
    if output.tell() > IMAGE_LIMIT:
        raise PetError(413, "変換後の画像が12 MiBを超えています。")
    return output.getvalue()


def _asset() -> Path:
    configured = os.getenv("AOITALK_PET_DATA_DIR", "").strip()
    root = Path(configured) if configured else HOME_ROOT / "data" / "web-pets"
    if not root.is_absolute() or root == Path(root.anchor) or ".." in root.parts:
        raise ValueError("invalid pet data directory")
    return assert_no_links(root / "registered-pet.asset", allow_missing=True)


def _regular(path: Path) -> os.stat_result:
    info = assert_no_links(path).lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("not a private pet asset")
    return info


def _header(stream) -> dict:
    info = os.fstat(stream.fileno())
    prefix = stream.read(_PREFIX.size)
    if len(prefix) != _PREFIX.size:
        raise ValueError("missing pet header")
    magic, size = _PREFIX.unpack(prefix)
    if magic != _MAGIC or not 0 < size <= _HEADER_LIMIT:
        raise ValueError("invalid pet header")
    data = json.loads(stream.read(size).decode("utf-8"))
    if not isinstance(data, dict) or data.get("format") != 1:
        raise ValueError("invalid pet format")
    length = data.get("imageBytes")
    if (type(length) is not int or not 0 < length <= IMAGE_LIMIT
            or info.st_size != _PREFIX.size + size + length
            or not re.fullmatch("[a-f0-9]{64}", str(data.get("sha256")))
            or not re.fullmatch("[a-f0-9-]{36}", str(data.get("revision")))
            or not isinstance(data.get("updatedAt"), str)):
        raise ValueError("invalid pet fields")
    datetime.fromisoformat(data["updatedAt"].replace("Z", "+00:00"))
    data["manifest"] = _manifest(data.get("manifest"))
    return data


def _registered(path: Path) -> str:
    # A configured directory can contain files not owned by this service.
    # A matching filename alone is insufficient to overwrite or delete one.
    info = _regular(path)
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("pet changed during open")
        return _header(stream)["revision"]


def _require_revision(path: Path, expected: str | None) -> None:
    """Caller holds _store_lock through publication or removal. None means create only."""
    try:
        current = _registered(path)
    except FileNotFoundError:
        current = None
    if current != expected:
        raise PetError(412, "ペットの登録状態が変更されました。再読み込みしてください。")


def _public(header: dict) -> dict:
    return {key: header[key] for key in ("revision", "updatedAt", "manifest")}


def read_pet(revision: str | None = None) -> dict | bytes | None:
    with _store_lock:
        path = _asset()
        try:
            info = _regular(path)
        except FileNotFoundError:
            if revision is not None:
                raise PetError(404, "サーバーにペットは登録されていません。") from None
            return None
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError("pet changed during open")
            header = _header(stream)
            if revision is None:
                return _public(header)
            if revision != header["revision"]:
                raise PetError(409, "ペットが更新されました。再読み込みしてください。")
            image = stream.read(header["imageBytes"])
            if len(image) != header["imageBytes"] or hashlib.sha256(image).hexdigest() != header["sha256"]:
                raise ValueError("pet checksum mismatch")
            _check_png(image)
            return image


def save_pet(text: str, data: bytes, expected_revision: str | None) -> dict:
    if len(text.encode("utf-8")) > MANIFEST_LIMIT:
        raise PetError(413, "pet.jsonは16 KiB以下にしてください。")
    try:
        manifest = _manifest(json.loads(text))
    except (ValueError, RecursionError) as exc:
        raise PetError(400, "Codex v2の定義と安全な相対パスを指定してください。") from exc
    image = _normalize_image(data)
    header = {
        "format": 1, "revision": str(uuid4()),
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "manifest": manifest, "imageBytes": len(image), "sha256": hashlib.sha256(image).hexdigest(),
    }
    encoded = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode()
    if len(encoded) > _HEADER_LIMIT:
        raise PetError(413, "ペット情報が大きすぎます。")
    with _store_lock:
        path = _asset()
        _require_revision(path, expected_revision)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        assert_no_links(path.parent)
        stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".upload-", suffix=".tmp", delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(_PREFIX.pack(_MAGIC, len(encoded)))
                stream.write(encoded)
                stream.write(image)
                stream.flush()
                os.fsync(stream.fileno())
            if expected_revision is None:
                try:
                    os.link(temporary, path)
                except FileExistsError as exc:
                    raise PetError(412, "このサーバーには既にペットが登録されています。") from exc
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return _public(header)


def delete_pet(expected_revision: str) -> None:
    if not expected_revision:
        raise PetError(428, "削除するペットの版を指定してください。")
    with _store_lock:
        path = _asset()
        _require_revision(path, expected_revision)
        try:
            path.unlink()
        except FileNotFoundError as exc:
            raise PetError(412, "ペットの登録は既に削除されています。") from exc
