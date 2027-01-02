"""Keep the supervisor and launcher in the home cache, keyed by fixed source.

Builds and launches use the same source digest. Binaries in use never need to
be overwritten, and Cargo's target directory is shared by all revisions.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Mapping

SCHEMA = "aoitalk-native-bin/v1"
PACKAGE = "aoitalk-supervisor"
NAMES = ("aoitalk-supervisor.exe", "aoitalk-launcher.exe")
MANIFEST = "manifest.json"
# Everything Cargo reads to build ``apps/supervisor`` (it has no local crate
# dependency). The other workspace members only need to exist.
SOURCE_FILES = ("Cargo.toml", "Cargo.lock", "rust-toolchain.toml")
OPTIONAL_SOURCE_FILES = (".cargo/config.toml", ".cargo/config")
SOURCE_TREE = "apps/supervisor"
EXCLUDED = {"target", "__pycache__"}


class BinaryError(RuntimeError):
    """Operator-safe text. Never include command output or environment values."""


def _physical(path: Path) -> os.stat_result:
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise BinaryError(f"リンクされた入力・出力は使用できません。{path.name}")
    return info


def _file_digest(path: Path) -> str:
    if not stat.S_ISREG(_physical(path).st_mode):
        raise BinaryError(f"通常ファイルが必要です。{path.name}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sources(root: Path) -> dict[str, str]:
    """SHA-256 of every input of the two executables, by POSIX relative path."""
    files = {name: _file_digest(root / name) for name in SOURCE_FILES}
    for name in OPTIONAL_SOURCE_FILES:
        if os.path.lexists(root / name):
            files[name] = _file_digest(root / name)

    def visit(folder: Path) -> None:
        for path in sorted(folder.iterdir()):
            if path.name in EXCLUDED:
                continue
            if stat.S_ISDIR(_physical(path).st_mode):
                visit(path)
            else:
                files[path.relative_to(root).as_posix()] = _file_digest(path)

    tree = root / SOURCE_TREE
    _physical(tree)
    visit(tree)
    return files


def source_digest(root: Path) -> str:
    canonical = json.dumps(
        sources(root), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def store(root: Path) -> Path:
    return root / "cache" / "native-bin"


def _folder(root: Path, digest: str) -> Path:
    folder = store(root) / digest
    for part in (root / "cache", store(root), folder):
        if not stat.S_ISDIR(_physical(part).st_mode):
            raise BinaryError("実行ファイルの保存先が不正です。")
    return folder


def resolve(root: Path, name: str, *, source: Path | None = None) -> Path:
    """Resolve against the selected source or an explicit build candidate."""
    if name not in NAMES:
        raise BinaryError("不明な実行ファイルです。")
    try:
        # edition:personal begin dev
        if source is None:
            from scripts.runtime_snapshot import selected_source

            source = selected_source(root)
        # edition:personal end dev
        digest = source_digest(source or root)
        folder = _folder(root, digest)
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        expected = (
            manifest["files"][name]
            if manifest.get("schema") == SCHEMA and manifest.get("source") == digest
            else None
        )
        if expected is None or _file_digest(folder / name) != expected:
            raise BinaryError("manifest")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        raise BinaryError(
            f"{name} と実行世代のソースを照合できません。"
        ) from None
    return folder / name


def install(
    root: Path, built: Mapping[str, Path], *, source: Path
) -> Path:
    """Copy built executables to the directory of ``digest`` (current sources)."""
    digest = source_digest(source)
    base = store(root)
    base.mkdir(parents=True, exist_ok=True)
    for part in (root / "cache", base):
        _physical(part)
    temp = root / "temp"
    temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="native-bin-", dir=temp) as directory:
        stage = Path(directory) / digest
        stage.mkdir()
        files = {}
        for name, path in built.items():
            if name not in NAMES:
                raise BinaryError("不明な実行ファイルです。")
            shutil.copyfile(path, stage / name)
            files[name] = _file_digest(stage / name)
        manifest = {"schema": SCHEMA, "source": digest, "files": files}
        (stage / MANIFEST).write_text(
            json.dumps(manifest, sort_keys=True), encoding="utf-8"
        )
        target = base / digest
        if os.path.lexists(target):
            # Another build of the same sources may have finished first. A
            # directory that is in use is never replaced; a broken one is.
            try:
                for name in built:
                    if resolve(root, name, source=source) != target / name:
                        raise BinaryError("mismatch")
                return target
            except BinaryError:
                shutil.rmtree(target)
        os.rename(stage, target)
    _physical(target)
    return target


def _cargo_environment(environ: Mapping[str, str], root: Path) -> dict[str, str]:
    env = dict(environ)
    env.setdefault("CARGO_TARGET_DIR", str(root / "target"))
    env["RUSTUP_AUTO_INSTALL"] = "0"
    return env


def _executables(log: str, root: Path) -> dict[str, Path]:
    manifest = root / SOURCE_TREE / "Cargo.toml"
    found: dict[str, Path] = {}
    for line in log.splitlines():
        if not line.startswith("{"):
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get("reason") != "compiler-artifact" or not message.get(
            "executable"
        ):
            continue
        if os.path.normcase(message.get("manifest_path", "")) != os.path.normcase(
            str(manifest)
        ):
            continue
        path = Path(message["executable"])
        if path.name in NAMES:
            found[path.name] = path
    if set(found) != set(NAMES):
        raise BinaryError(
            "Cargo の出力に Supervisor と launcher の実行ファイルがありません。"
        )
    return found


def build(root: Path, environ: Mapping[str, str] | None = None, *, source: Path) -> Path:
    from scripts.build_native_runtime import msvc_environment

    env = _cargo_environment(os.environ if environ is None else environ, root)
    env = msvc_environment(source, env)
    try:
        result = subprocess.run(
            [
                "cargo",
                "build",
                "--release",
                "--locked",
                "--package",
                PACKAGE,
                "--bins",
                "--message-format=json-render-diagnostics",
                "--manifest-path",
                str(source / "Cargo.toml"),
            ],
            cwd=source,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise BinaryError("cargo を起動できません。") from exc
    if result.returncode:
        raise BinaryError(
            f"Supervisor と launcher のビルドに失敗しました。終了コード {result.returncode}"
        )
    built = _executables(result.stdout.decode("utf-8", errors="replace"), source)
    return install(root, built, source=source)


def ensure(root: Path, environ: Mapping[str, str] | None = None, *, source: Path) -> tuple[str, bool]:
    """Return ``(digest, built)``; build only when the current pair is missing."""
    try:
        for name in NAMES:
            resolve(root, name, source=source)
        return source_digest(source), False
    except BinaryError:
        pass
    folder = build(root, environ, source=source)
    for name in NAMES:
        resolve(root, name, source=source)
    return folder.name, True
