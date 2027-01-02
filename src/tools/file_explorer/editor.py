"""Lossless, conditional text replacement shared by personal and project files."""

from __future__ import annotations

import codecs
from contextlib import contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from typing import Callable

from filelock import FileLock

from ...services.workspace_private_storage import private_directory
from ..text_content import decode_text_bytes


class ChangedFile(ValueError):
    def __init__(self):
        super().__init__("このファイルは別の場所で変更されました。下書きを残して最新版を確認してください。")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def bounded_bytes(path: Path, limit: int) -> bytes:
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("ファイルサイズが編集上限を超えています。")
    return data


def _encode(text: str, encoding: str) -> bytes:
    signature = {
        "utf-16-le": codecs.BOM_UTF16_LE, "utf-16-be": codecs.BOM_UTF16_BE,
        "utf-32-le": codecs.BOM_UTF32_LE, "utf-32-be": codecs.BOM_UTF32_BE,
        "utf-8": b"", "utf-8-sig": b"", "cp932": b"",
    }.get(encoding)
    if signature is None:
        raise ValueError("この文字コードは読み取り専用です。")
    payload = text.encode(encoding, errors="strict")
    if payload.decode(encoding, errors="strict") != text:
        raise ValueError("この文字コードでは一部の文字が変化するため保存できません。")
    return signature + payload


def editable(raw: bytes, text: str, encoding: str) -> bool:
    try:
        # Some CP932 byte pairs have the same Unicode mapping. Silently
        # replacing them, or normalizing a mixed line-ending file, loses data.
        return _encode(text, encoding) == raw and len(set(re.findall(r"\r\n|\r|\n", text))) <= 1
    except ValueError:
        return False


def _encode_edit(
    target: Path, raw: bytes, draft: str, extensions: set[str] | frozenset[str],
) -> bytes:
    source, encoding = decode_text_bytes(raw, path=target, known_text_extensions=extensions)
    if not editable(raw, source, encoding):
        raise ValueError("元のバイト列を保持できない文字コードまたは混在改行です。")
    first = re.search(r"\r\n|\r|\n", source)
    if first:
        draft = re.sub(r"\r\n|\r|\n", first.group(), draft)
    result = _encode(draft, encoding)
    check, _ = decode_text_bytes(result, path=target, known_text_extensions=extensions)
    if check != draft:
        raise ValueError("保存後の読取結果が入力と一致しません。")
    return result


@contextmanager
def writer(root: Path, target: Path):
    """Bound the number of locks while coordinating all AoiTalk file writers."""
    lock_dir = private_directory(root, "locks", create=True)
    bucket = digest(os.fsencode(os.path.normcase(str(target.resolve()))))[:3]
    lock = lock_dir / f"file-editor-{bucket}.lock"
    if os.path.lexists(lock):
        info = lock.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("保存ロックを確認できません。")
    with FileLock(str(lock), timeout=10):
        yield


def replace_text(
    root: Path, target: Path, content: str, *, encoding: str, expected: str | None,
    limit: int, extensions: set[str] | frozenset[str], recheck: Callable[[], bool],
    publication=None, capture=None,
) -> dict:
    if expected is not None and not re.fullmatch("[a-f0-9]{64}", expected):
        raise ValueError("ファイルの版が不正です。")
    with writer(root, target):
        if not recheck():
            raise ChangedFile()
        exists = target.is_file()
        if expected is not None:
            if not exists or target.stat().st_size > limit:
                raise ChangedFile()
            original = bounded_bytes(target, limit)
            if not hmac.compare_digest(digest(original), expected):
                raise ChangedFile()
            data = _encode_edit(target, original, content, extensions)
        else:
            # Older clients may omit the version. Preserve their explicit
            # encoding but publish atomically and serialize with current clients.
            data = content.encode(encoding, errors="strict")
        if len(data) > limit:
            raise ValueError("ファイルサイズが編集上限を超えています。")
        fd, name = tempfile.mkstemp(dir=target.parent, prefix=".editor-", suffix=".tmp")
        staging = Path(name)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            if exists:
                shutil.copymode(target, staging)
            receipt = capture(staging, target) if publication is not None else None
            if not recheck():
                raise ChangedFile()
            if exists:
                if not target.is_file() or (
                    expected is not None and not hmac.compare_digest(digest(bounded_bytes(target, limit)), expected)
                ):
                    raise ChangedFile()
                os.replace(staging, target)
            else:
                try:
                    os.link(staging, target)
                except FileExistsError as error:
                    raise ChangedFile() from error
            if publication is not None:
                publication(receipt)
        finally:
            staging.unlink(missing_ok=True)
        return {"size_bytes": len(data), "etag": digest(data)}
