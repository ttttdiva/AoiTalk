"""Install and verify the pinned Torchcast Decision 4B artifact. Standard library only.

Files come from the public Hugging Face repository at one pinned revision, with
no token. Weights are checked by size and SHA-256, the serving package by the git
blob ids of that revision. 41's ``scripts/prepare_torchcast_decision.py`` pins the
same values (a test keeps the two in step).
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

REPO = "torchcast-ai/torchcast-decision-4b"
REVISION = "492bfb19662f3c6e601cc9c4bd2911ac95609ed4"
HUB = "https://huggingface.co"
WEIGHTS = {
    "model-00001-of-00003.safetensors": (4958192864, "13d6c12effda844c0da68b83e3e962f326fca2fb9443ea4c1447070171fe15ce"),
    "model-00002-of-00003.safetensors": (4993498424, "2a4fc379d3a38688df68e1af6d0c179c71d60e8047757100592585689e4abb5b"),
    "model-00003-of-00003.safetensors": (398327248, "9132529e66cac3079a828b70ff720888e735b62dcc8a839f7c42730ef896d42c"),
}
SOURCE = {
    "__init__.py": "eb5f0b528ff25857e2c5a9723a4cd15bb9d56359",
    "_pin_triton.py": "c3b8ccdecb2749d10649c5647cedcbe168da8f84",
    "check.py": "653a3a205c94651a3fd40ebf4cb4873d341e38e2",
    "model.py": "a3aa2405cecbf6221a95d671d2aad81612b0d297",
    "render.py": "562be7ee0324ed8998e0d5056120240607f22087",
    "server.py": "026be9d77f17c45b26f874d6c692f450005d4048",
}
REQUIRED = ("decision_config.json", "config.json", "tokenizer.json")
MARKER = ".verified-revision"
REQUIRED_FREE_BYTES = 22_000_000_000
_CHUNK = 4 * 1024 * 1024


class PrepareError(Exception):
    """A stable code only: never a URL with a query, a header or a response body."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sources(path: Path) -> None:
    for name, expected in SOURCE.items():
        try:
            contents = (path / "torchcast_decision" / name).read_bytes()
        except OSError:
            raise PrepareError("source_missing") from None
        if hashlib.sha1(f"blob {len(contents)}\0".encode() + contents).hexdigest() != expected:
            raise PrepareError("source_mismatch")
    if any(not (path / name).is_file() for name in REQUIRED):
        raise PrepareError("artifact_missing")


def verify_weight(path: Path, name: str) -> None:
    size, expected = WEIGHTS[name]
    file = path / name
    try:
        if file.stat().st_size != size:
            raise PrepareError("weight_size_mismatch")
    except OSError:
        raise PrepareError("weight_missing") from None
    if _sha256(file) != expected:
        raise PrepareError("weight_hash_mismatch")


def verify(path: Path) -> None:
    verify_sources(path)
    for name in WEIGHTS:
        verify_weight(path, name)


def installed(path: Path) -> bool:
    """The marker written after a full verification names the pinned revision."""
    try:
        return (path / MARKER).read_text(encoding="ascii").strip() == REVISION
    except (OSError, UnicodeError):
        return False


def _open(url: str, *, start: int = 0, timeout: float = 60.0):
    request = urllib.request.Request(url, headers={"User-Agent": "aoitalk-decision"})
    if start:
        request.add_header("Range", f"bytes={start}-")
    return urllib.request.urlopen(request, timeout=timeout)  # noqa: S310 - fixed https host


def _file_url(hub: str, name: str) -> str:
    return f"{hub}/{REPO}/resolve/{REVISION}/{urllib.parse.quote(name)}"


def list_files(hub: str = HUB) -> list[str]:
    try:
        with _open(f"{hub}/api/models/{REPO}/revision/{REVISION}") as response:
            data = json.loads(response.read(4_000_000))
        names = [row["rfilename"] for row in data["siblings"]]
    except (OSError, ValueError, KeyError, TypeError):
        raise PrepareError("listing_failed") from None
    safe = []
    for name in names:
        parts = Path(name).parts
        if not isinstance(name, str) or not parts or Path(name).is_absolute() or ".." in parts or ":" in name:
            raise PrepareError("listing_invalid")
        safe.append(name)
    return safe


def download(hub: str, name: str, target: Path, *, size: int | None = None, retries: int = 5) -> None:
    """Resumable download into ``<target>.part``; replaces ``target`` only when complete."""
    part = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(retries):
        start = part.stat().st_size if part.is_file() else 0
        if size is not None and start == size:
            break
        if size is not None and start > size:
            part.unlink()
            start = 0
        try:
            with _open(_file_url(hub, name), start=start) as response:
                if start and response.status != 206:
                    start = 0
                with part.open("ab" if start else "wb") as out:
                    shutil.copyfileobj(response, out, _CHUNK)
            if size is None or part.stat().st_size == size:
                break
        except (OSError, urllib.error.URLError, http.client.HTTPException):
            continue
    else:
        raise PrepareError("download_failed")
    if size is not None and part.stat().st_size != size:
        raise PrepareError("download_failed")
    os.replace(part, target)


def prepare(path: Path, *, hub: str = HUB, progress: Callable[[str], None] = lambda _: None) -> Path:
    """Verify an existing installation or download the pinned revision into ``path``."""
    path = Path(path).resolve()
    if installed(path):
        verify_sources(path)
        for name in WEIGHTS:
            if (path / name).stat().st_size != WEIGHTS[name][0]:
                raise PrepareError("weight_size_mismatch")
        return path
    path.mkdir(parents=True, exist_ok=True)
    missing = [name for name in WEIGHTS if not (path / name).is_file()]
    need = sum(WEIGHTS[name][0] for name in missing)
    if need and shutil.disk_usage(path).free < min(REQUIRED_FREE_BYTES, need + 1_000_000_000):
        raise PrepareError("disk_full")
    for name in list_files(hub):
        if name in WEIGHTS:
            continue
        progress(name)
        download(hub, name, path / name)
    verify_sources(path)
    for name in missing:
        progress(name)
        download(hub, name, path / name, size=WEIGHTS[name][0])
    verify(path)
    (path / MARKER).write_text(REVISION + "\n", encoding="ascii")
    return path
