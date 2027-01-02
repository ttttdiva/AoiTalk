"""Workspace-owned operational directories. Reads never create the namespace."""

import stat
from pathlib import Path


class UnsafeManagementDirectory(OSError):
    """An internal namespace was replaced with a non-directory or a link."""


def _check_directory(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise UnsafeManagementDirectory(f"Unsafe workspace management directory: {path}")
    return True


def private_directory(root: Path, name: str, *, create: bool = False) -> Path:
    """Resolve a trusted internal name without following a replaced parent or leaf."""
    parent = root / ".aoitalk"
    for directory in (parent, parent / name):
        exists = _check_directory(directory)
        if create and not exists:
            directory.mkdir(exist_ok=True)
            _check_directory(directory)
    return parent / name


def workspace_lock_directory(root: Path) -> Path:
    """Keep every lock together until a stopped migration."""
    legacy = root / ".locks"
    if _check_directory(legacy):
        return legacy
    return private_directory(root, "locks")
