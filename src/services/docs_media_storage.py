"""Trusted storage root for managed Docs media."""
from __future__ import annotations

import os
from pathlib import Path

from .storage_roots import StorageError, assert_no_links


def docs_media_root(workspace_root: str | os.PathLike[str]) -> Path:
    """Use the workspace in legacy mode; never fall back from a configured root."""
    raw = os.environ.get("AOITALK_DOCS_MEDIA_ROOT", "").strip()
    if not raw:
        return Path(workspace_root).absolute()
    root = Path(raw)
    if (not root.is_absolute() or root == Path(root.anchor) or ".." in root.parts
            or raw.startswith(("\\\\?\\", "\\\\.\\"))):
        raise ValueError("AOITALK_DOCS_MEDIA_ROOT must be an absolute, non-root directory")
    try:
        root = assert_no_links(root)
        if not root.is_dir():
            raise ValueError("Invalid Docs media storage root")
    except (OSError, StorageError) as exc:
        raise ValueError("Docs media storage root is unavailable") from exc
    try:
        workspace = Path(workspace_root).absolute().resolve(strict=False)
        resolved_root = root.resolve(strict=True)
        if (resolved_root.is_relative_to(workspace) or workspace.is_relative_to(resolved_root)
                or (workspace.exists() and os.path.samefile(workspace, resolved_root))):
            raise ValueError("Docs media storage must be separate from the workspace")
    except OSError as exc:
        raise ValueError("Docs media storage root is unavailable") from exc
    return root


def is_docs_media(mime_type: str | None) -> bool:
    return (mime_type or "").strip().lower().split(";", 1)[0].startswith(("image/", "video/"))
