"""Prepare the verified official qdrant.exe for native Windows Qdrant.

Downloads (unless a verified copy already exists) the official Qdrant
1.16.3 Windows release zip, verifies its SHA256 against the GitHub release
asset digest, extracts only ``qdrant.exe`` and verifies the extracted
binary SHA256 before placing it at ``cache/qdrant-server/qdrant.exe``.

The script never installs, registers, or starts anything. It only writes
inside the repository ``cache/`` directory (git-ignored). No production
data, WSL, or Docker is touched.
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import urllib.request
import zipfile

VERSION = "1.16.3"
ZIP_NAME = "qdrant-x86_64-pc-windows-msvc.zip"
ZIP_URL = f"https://github.com/qdrant/qdrant/releases/download/v{VERSION}/{ZIP_NAME}"
ZIP_SHA256 = "a1159282922776a05bdeaad9e90c85d8d1ca0bc90d9e5e4add56133e15748753"
EXE_NAME = "qdrant.exe"
EXE_SHA256 = "ca7e66811b2ff66d2c226bee60098b9f28a9f34e643ddf6f617b31293a47266a"
_CHUNK_SIZE = 1024 * 1024


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _verify(path: Path, expected: str, label: str) -> None:
    actual = _sha256_file(path)
    if actual != expected:
        raise ValueError(f"{label} SHA256 mismatch: got {actual}, expected {expected}")


def _download_zip(url: str, destination: Path) -> None:
    """Stream-download a file without loading it fully into RAM."""
    with urllib.request.urlopen(url, timeout=120) as response:
        with open(destination, "wb") as handle:
            while True:
                chunk = response.read(_CHUNK_SIZE)
                if not chunk:
                    break
                handle.write(chunk)


def _extract_exe(zip_path: Path, target: Path) -> None:
    """Extract only qdrant.exe from the zip and verify it before install."""
    with zipfile.ZipFile(zip_path) as archive:
        if EXE_NAME not in archive.namelist():
            raise ValueError(f"{zip_path} does not contain {EXE_NAME}")
        with archive.open(EXE_NAME) as source:
            fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as handle:
                    shutil.copyfileobj(source, handle, length=_CHUNK_SIZE)
                _verify(Path(tmp_name), EXE_SHA256, EXE_NAME)
                os.replace(tmp_name, target)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise


def prepare(*, repo_root: Path, zip_path: Path | None, force: bool, no_download: bool) -> Path:
    """Return the prepared qdrant.exe path, downloading only when needed."""
    cache_dir = repo_root / "cache" / "qdrant-server"
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / EXE_NAME
    if target.is_file() and not force:
        try:
            _verify(target, EXE_SHA256, EXE_NAME)
        except ValueError:
            print(f"existing {target} failed verification; replacing it", file=sys.stderr)
        else:
            print(f"already prepared: {target}")
            return target
    cached_zip = cache_dir / ZIP_NAME
    if zip_path is not None:
        if not zip_path.is_file():
            raise FileNotFoundError(f"zip not found: {zip_path}")
        _verify(zip_path, ZIP_SHA256, ZIP_NAME)
        source_zip = zip_path
    elif cached_zip.is_file():
        _verify(cached_zip, ZIP_SHA256, ZIP_NAME)
        source_zip = cached_zip
    elif no_download:
        raise FileNotFoundError(
            f"no verified {ZIP_NAME} available (checked {cached_zip}); refusing to download"
        )
    else:
        fd, tmp_name = tempfile.mkstemp(prefix=ZIP_NAME + ".", dir=cache_dir)
        os.close(fd)
        try:
            print(f"downloading {ZIP_URL}")
            _download_zip(ZIP_URL, Path(tmp_name))
            _verify(Path(tmp_name), ZIP_SHA256, ZIP_NAME)
            os.replace(tmp_name, cached_zip)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        source_zip = cached_zip
    _extract_exe(source_zip, target)
    print(f"prepared: {target}")
    print(f"  zip SHA256: {ZIP_SHA256}")
    print(f"  exe SHA256: {EXE_SHA256}")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--zip-path", type=Path, default=None, help="Use an already-downloaded official zip")
    parser.add_argument("--force", action="store_true", help="Re-verify and re-extract even if prepared")
    parser.add_argument("--no-download", action="store_true", help="Never download; use a local zip only")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        print("prepare_qdrant_native.py runs on Windows only (qdrant.exe)", file=sys.stderr)
        return 1
    try:
        prepare(repo_root=args.repo_root, zip_path=args.zip_path, force=args.force, no_download=args.no_download)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"prepare failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
