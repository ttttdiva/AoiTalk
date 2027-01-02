"""Disk-backed ZIP for workspace downloads.

Like the Files download, the archive is written completely to a temporary file
before the response starts, so every entry carries its real sizes and the
response has a Content-Length. Streamed ZIPs (data descriptors, unknown sizes)
are cut off by some managed networks.
"""
from __future__ import annotations

import tempfile
import zipfile
from collections.abc import Iterable
from pathlib import Path

_CHUNK = 64 * 1024


def build_workspace_archive(files: Iterable[tuple[Path, str]], root_name: str) -> Path:
    """Write ``files`` under ``root_name/`` into a temporary ZIP and return its path."""
    with tempfile.NamedTemporaryFile(prefix="aoitalk-app-archive-", suffix=".zip", delete=False) as handle:
        archive_path = Path(handle.name)
    try:
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            names = set()
            for path, relative in files:
                key = relative.casefold()
                if key in names:
                    raise ValueError("大文字小文字だけが異なる重複パスがあるためZIPを作成できません")
                names.add(key)
                info = zipfile.ZipInfo.from_file(path, f"{root_name}/{relative}")
                info.compress_type = zipfile.ZIP_DEFLATED
                with path.open("rb") as source, archive.open(info, "w", force_zip64=True) as target:
                    while data := source.read(_CHUNK):
                        target.write(data)
            if not names:
                raise FileNotFoundError("選択されたファイルを読み込めません")
    except BaseException:
        archive_path.unlink(missing_ok=True)
        raise
    return archive_path
