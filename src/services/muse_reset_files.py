"""Windows Muse reset file port.

The caller MUST hold a cross-process admission lock excluding all config and cookie
writers throughout each reset, including the gap between closing the config hold
and ReplaceFileW. This module does not supply that lock. Backups are retained.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import uuid

from .muse_existing_auth import inspect_existing_muse_auth
from .muse_reset_service import FileSnapshot, ResetConflict

_FLAGS = 1 | 2 | 4
_REPARSE = 0x400
# ReplaceFileW cannot safely preserve these special storage semantics.
_UNSUPPORTED = 0x1 | 0x2 | 0x4 | 0x200 | 0x800 | 0x1000 | 0x4000 | 0x40000


@dataclass(frozen=True)
class _File:
    data: bytes = field(repr=False)
    identity: tuple = field(repr=False)
    security: bytes = field(repr=False)


@dataclass(frozen=True)
class _Token:
    config: _File = field(repr=False)
    cookie: _File = field(repr=False)
    backup: Path | None = field(default=None, repr=False, compare=False)


def _windows():
    if os.name != "nt":
        raise RuntimeError("Muse file operations require Windows")
    return ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)


def _check_path(path: Path) -> None:
    # Check every existing component before following it, including the root.
    for part in (path, *path.parents):
        st = part.lstat()
        if st.st_file_attributes & _REPARSE:
            raise ValueError("reparse point")


def _security(path: Path) -> bytes:
    _, adv = _windows()
    fn = adv.GetFileSecurityW
    fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    fn.restype = wintypes.BOOL
    size = wintypes.DWORD()
    fn(str(path), _FLAGS, None, 0, ctypes.byref(size))
    if not size.value:
        raise OSError("security unavailable")
    buf = ctypes.create_string_buffer(size.value)
    if not fn(str(path), _FLAGS, buf, size.value, ctypes.byref(size)):
        raise OSError("security unavailable")
    return buf.raw[:size.value]


def _same_security(left: bytes, right: bytes) -> bool:
    """Compare owner/group/DACL including rights; ignore inherited-ACE provenance.

    ReplaceFileW may remove INHERITED_ACE and AUTO_INHERITED on its backup;
    these flags do not change access on a file. Protection and ACE rights remain
    part of the comparison.
    """
    def canonical(data: bytes) -> bytes:
        result = bytearray(data)
        control = int.from_bytes(result[2:4], "little") & ~0x400
        result[2:4] = control.to_bytes(2, "little")
        offset = int.from_bytes(result[16:20], "little")
        if offset:
            count = int.from_bytes(result[offset + 4:offset + 6], "little")
            pos = offset + 8
            for _ in range(count):
                result[pos + 1] &= ~0x10
                pos += int.from_bytes(result[pos + 2:pos + 4], "little")
        return bytes(result)
    return canonical(left) == canonical(right)

def _set_security(path: Path, descriptor: bytes) -> None:
    _, adv = _windows()
    fn = adv.SetFileSecurityW
    fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID]
    fn.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(descriptor)
    if not fn(str(path), _FLAGS, buf):
        raise OSError("security setting failed")


def _hold(path: Path):
    kernel, _ = _windows()
    fn = kernel.CreateFileW
    fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    fn.restype = wintypes.HANDLE
    handle = fn(str(path), 0x80000000, 1, None, 3, 0x80 | 0x200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise OSError("file hold failed")
    return handle


def _close(handle) -> None:
    kernel, _ = _windows()
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle(handle)


def _read(path: Path, limit: int) -> _File:
    _check_path(path)
    st = path.stat()
    attrs = st.st_file_attributes
    if attrs & (_REPARSE | _UNSUPPORTED) or not path.is_file():
        raise ValueError("unsupported file attributes")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError("file size unsupported")
    return _File(data, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, attrs), _security(path))


def _replace(config: Path, stage: Path, backup: Path) -> None:
    kernel, _ = _windows()
    fn = kernel.ReplaceFileW
    fn.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
    fn.restype = wintypes.BOOL
    if not fn(str(config), str(stage), str(backup), 0, None, None):
        raise OSError("Muse replacement outcome unknown")


def _stage(config: Path, data: bytes, security: bytes) -> Path:
    path = config.parent / (".muse-reset-stage-" + uuid.uuid4().hex)
    # A newly created file starts with inherited security; install the original
    # descriptor before writing any private bytes.
    with path.open("xb") as stream:
        if _security(path) != security:
            _set_security(path, security)
        if _security(path) != security:
            raise OSError("security verification failed")
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if _read(path, 64 * 1024).security != security:
        raise OSError("security verification failed")
    return path


class MuseResetFiles:
    """File methods for ResetPorts; requires the admission lock described above."""

    async def read_file(self, target) -> FileSnapshot:
        try:
            _windows()
            root = Path(target["state_root"])
            config = root / ".config" / "muse-cli" / "config.json"
            _check_path(config)
            first = _hold(config)
            try:
                raw_config = json.loads(_read(config, 64 * 1024).data.decode("utf-8"))
                cookie_path = Path(raw_config.get("cookies_file", str(root / ".config" / "muse-cli" / "cookies.txt")))
                if not cookie_path.is_absolute():
                    cookie_path = root / cookie_path
                _check_path(cookie_path)
                auth = inspect_existing_muse_auth(root)
                _check_path(auth.cookie_path)
                second = _hold(auth.cookie_path)
                try:
                    c = _read(config, 64 * 1024)
                    cookie = _read(auth.cookie_path, 256 * 1024)
                    # Bind the helper's derived identity to these held bytes.
                    if inspect_existing_muse_auth(root) != auth:
                        raise ValueError("identity changed")
                    return FileSnapshot(auth, _Token(c, cookie), cookie.data)
                finally:
                    _close(second)
            finally:
                _close(first)
        except Exception:
            raise ResetConflict("Muse file state unavailable") from None

    async def replace_file(self, before: FileSnapshot, vm_id: str) -> FileSnapshot:
        if not isinstance(vm_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", vm_id):
            raise ResetConflict("Muse assignment unavailable")
        config = before.auth.state_root / ".config" / "muse-cli" / "config.json"
        try:
            value = json.loads(before.token.config.data.decode("utf-8"))
            value["vm_id"] = vm_id
            data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(data) > 64 * 1024:
                raise ValueError("config too large")
            stage = _stage(config, data, before.token.config.security)
            backup = config.parent / (".muse-reset-backup-" + uuid.uuid4().hex)
            config_hold = _hold(config)
            try:
                cookie_hold = _hold(before.auth.cookie_path)
                try:
                    current = await self.read_file({"state_root": str(before.auth.state_root)})
                    if current != before:
                        raise ValueError("file changed")
                    _close(config_hold)
                    config_hold = None
                    # From this point every failure is potentially uncertain.
                    try:
                        _replace(config, stage, backup)
                        written = await self.read_file({"state_root": str(before.auth.state_root)})
                        saved = _read(backup, 64 * 1024)
                        if (written.token.config.data != data or not _same_security(written.token.config.security, before.token.config.security)
                                or written.token.cookie != before.token.cookie or saved.data != before.token.config.data
                                or saved.identity[:2] != before.token.config.identity[:2]
                                or not _same_security(saved.security, before.token.config.security)):
                            raise OSError("replacement verification failed")
                        return FileSnapshot(written.auth, _Token(written.token.config, written.token.cookie, backup), written.cookie_bytes)
                    except Exception:
                        raise RuntimeError("Muse replacement outcome unknown") from None
                finally:
                    _close(cookie_hold)
            finally:
                if config_hold is not None:
                    _close(config_hold)
        except RuntimeError:
            raise
        except Exception:
            raise ResetConflict("Muse file changed") from None

    async def rollback_file(self, before: FileSnapshot, written: FileSnapshot) -> bool:
        try:
            config = before.auth.state_root / ".config" / "muse-cli" / "config.json"
            backup = written.token.backup
            if backup is None:
                return False
            saved = _read(backup, 64 * 1024)
            if (saved.data != before.token.config.data or saved.identity[:2] != before.token.config.identity[:2]
                    or not _same_security(saved.security, before.token.config.security)):
                return False
            stage = _stage(config, saved.data, saved.security)
            config_hold = _hold(config)
            try:
                cookie_hold = _hold(before.auth.cookie_path)
                try:
                    backup_hold = _hold(backup)
                    try:
                        current = await self.read_file({"state_root": str(before.auth.state_root)})
                        if current != written or _read(backup, 64 * 1024) != saved:
                            return False
                        _close(config_hold)
                        config_hold = None
                        _replace(config, stage, config.parent / (".muse-reset-rollback-" + uuid.uuid4().hex))
                        restored = await self.read_file({"state_root": str(before.auth.state_root)})
                        return (restored.token.config.data == saved.data and _same_security(restored.token.config.security, saved.security)
                                and restored.token.cookie == before.token.cookie and restored.auth == before.auth)
                    finally:
                        _close(backup_hold)
                finally:
                    _close(cookie_hold)
            finally:
                if config_hold is not None:
                    _close(config_hold)
        except Exception:
            return False
