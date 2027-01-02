"""Verify the immutable 87 distribution and prepare Android's private APK assets."""

from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import stat
import zipfile
from pathlib import Path
from typing import Any

PACKAGE_NAME = "@aoitalk/seethrough-rig-runtime"
REPOSITORY = "https://github.com/ttttdiva/87_see-though_rig.git"
# An altered file and a regenerated local checksum list must not pass together.
PROVENANCE_SHA256 = "d26164dadda893f730b770c83006699689fe9fed44d4b0da548b95349007b7e0"
# The four packaged ELF files are the unchanged jni entries from
# io.github.dokar3:quickjs-kt-android:1.0.3. The wave bank is exported deterministically.
NATIVE_ENGINE = {
    "arm64-v8a": "f96742271e4283b03efa7d06e3a56d7a296d8a27a8f707244aa44152a5059ff4",
    "armeabi-v7a": "d14f5a6bb8bb717eff2afd4226c0d6fb7ba4e135366d5f1d592eec9743e97241",
    "x86": "0931360bc36d9d64ff1633a06b55517a4a53fb1258aff71ba668be44f649af9a",
    "x86_64": "cdfbfad09a5ee1e8c7f1dbb92c9178600a8facfd0307a63ead848984ef985e0a",
}
WAVE_SHA256 = "e58c00a1a46b5a503b39586cfdac0be416ae460e9ce95f5ec497fc4b087bce02"
PROJECT = Path(__file__).resolve().parents[1]
MAX_FILES = 128
MAX_TOTAL_BYTES = 8 * 1024 * 1024
ALLOWED_SUFFIXES = {".js", ".mjs", ".json", ".ts", ".md", ".txt"}
IMPORT = re.compile(r"""(?m)^\s*(?:import|export)\s+[^;\n]*?\bfrom\s*['"]([^'"]+)['"]""")


def _plain_path(path: Path) -> None:
    for part in (path, *path.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Links/reparse points are not allowed in build inputs: {part}")


def _read_object(data: bytes) -> dict[str, Any]:
    value = json.loads(data.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Runtime metadata must be an object")
    return value


def _bundle(source: Path) -> dict[str, bytes]:
    release_path = source.parent / "release.json"
    _plain_path(release_path)
    release = _read_object(release_path.read_bytes())
    revision = release.get("revision")
    if (release.get("repository") != REPOSITORY or release.get("protocol_version") != 1
            or not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision)
            or release.get("runtime") != {"abi": 1, "version": "0.4.0"}):
        raise ValueError("Unexpected runtime release identity")
    payload: dict[str, bytes] = {}
    total = 0
    for path in sorted(source.rglob("*")):
        _plain_path(path)
        if path.is_dir():
            continue
        if not path.is_file() or (path.suffix not in ALLOWED_SUFFIXES and path.name not in {"LICENSE", "NOTICE"}):
            raise ValueError(f"Unexpected runtime payload: {path.name}")
        total += path.stat().st_size
        if len(payload) >= MAX_FILES or total > MAX_TOTAL_BYTES:
            raise ValueError("Playback package exceeds its build payload limit")
        payload[path.relative_to(source).as_posix()] = path.read_bytes()
    package = _read_object(payload["package.json"])
    if hashlib.sha256(payload["runtime-provenance.json"]).hexdigest() != PROVENANCE_SHA256:
        raise ValueError("Runtime provenance is not the approved 87 distribution")
    provenance = _read_object(payload["runtime-provenance.json"])
    if (package.get("name") != PACKAGE_NAME or package.get("version") != release["runtime"]["version"]
            or provenance.get("package") != PACKAGE_NAME or provenance.get("version") != package["version"]
            or provenance.get("abi") != 1 or provenance.get("source_mode") != "git"
            or provenance.get("source_head") != revision or provenance.get("generator_commit") != revision):
        raise ValueError("Runtime provenance differs from the pinned release")
    seen = {"runtime-provenance.json"}
    for record in provenance["files"]:
        name = record["path"]
        if name in seen or name not in payload or record.get("source") not in {"generated", "git"}:
            raise ValueError("Runtime file is unlisted, duplicated or outside the release")
        seen.add(name)
        data = payload[name]
        if len(data) != record["size"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
            raise ValueError(f"Runtime checksum mismatch: {name}")
    if seen != payload.keys():
        raise ValueError("Unexpected unlisted runtime file")
    return payload


def _modules(payload: dict[str, bytes]) -> list[str]:
    """QuickJS loads the ES modules in dependency order without rewriting source."""
    ready: list[str] = []
    pending: set[str] = set()

    def visit(name: str) -> None:
        if name in ready:
            return
        if name in pending or name not in payload or not name.endswith(".js"):
            raise ValueError(f"Invalid runtime module: {name}")
        pending.add(name)
        for item in IMPORT.findall(payload[name].decode("utf-8")):
            if not item.startswith(("./", "../")):
                raise ValueError("External module reference")
            visit(posixpath.normpath(posixpath.join(posixpath.dirname(name), item)))
        pending.remove(name)
        ready.append(name)

    visit("index.js")
    return ready


def stage(source_root: Path, build_root: Path) -> Path:
    source_root = source_root.absolute()
    build_root = build_root.absolute()
    _plain_path(source_root)
    _plain_path(build_root)
    if not source_root.is_dir() or not build_root.is_dir() or source_root in build_root.parents or source_root == build_root:
        raise ValueError("Runtime source and owned build root must be separate directories")
    payload = _bundle(source_root)
    order = json.dumps(_modules(payload), ensure_ascii=False, separators=(",", ":")).encode()
    target = build_root / "rig"
    index = build_root / "rig-modules.json"
    if target.exists() or target.is_symlink() or index.exists() or index.is_symlink():
        _plain_path(target)
        _plain_path(index)
        staged: dict[str, bytes] = {}
        for file in target.rglob("*"):
            _plain_path(file)
            if file.is_file():
                staged[file.relative_to(target).as_posix()] = file.read_bytes()
        if staged == payload and index.read_bytes() == order:
            return target
        raise ValueError("Runtime staging destination is not identical; clean its generated output first")
    target.mkdir()
    for name, content in payload.items():
        file = target / name
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("xb") as output:
            output.write(content)
    with index.open("xb") as output:
        output.write(order)
    return target


def verify_apk(source_root: Path, apk: Path) -> None:
    """Read only. Signature and install checks are independent release gates."""
    _plain_path(apk.absolute())
    _plain_path(source_root.absolute())
    payload = _bundle(source_root)
    expected = {f"assets/rig/{key}": value for key, value in payload.items()}
    expected["assets/rig-modules.json"] = json.dumps(_modules(payload), separators=(",", ":")).encode()
    for name in ("rig-host.js", "quickjs-notices.txt"):
        asset = PROJECT / "apps/mobile/app/src/main/assets" / name
        _plain_path(asset)
        expected[f"assets/{name}"] = asset.read_bytes()
    digests = {f"lib/{abi}/libquickjs.so": digest for abi, digest in NATIVE_ENGINE.items()}
    digests["assets/chat/wave.json"] = WAVE_SHA256
    with zipfile.ZipFile(apk) as archive:
        seen: set[str] = set()
        for entry in archive.infolist():
            name = entry.filename
            if entry.is_dir():
                continue
            if name in seen or ".." in name.split("/") or "\\" in name or name.startswith("/"):
                raise ValueError(f"Duplicate or invalid APK path: {name}")
            seen.add(name)
            if name in expected:
                if entry.file_size != len(expected[name]) or archive.read(entry) != expected[name]:
                    raise ValueError(f"APK playback asset mismatch: {name}")
            elif name in digests:
                if entry.file_size > MAX_TOTAL_BYTES or hashlib.sha256(archive.read(entry)).hexdigest() != digests[name]:
                    raise ValueError(f"APK playback checksum mismatch: {name}")
            elif name.startswith("assets/rig/") or name.endswith("/libquickjs.so"):
                raise ValueError(f"Unknown playback entry: {name}")
        required = set(expected) | set(digests)
        if not required.issubset(seen):
            raise ValueError(f"APK playback files missing: {sorted(required - seen)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=PROJECT / "resources/seethrough-rig/runtime")
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("--build-root", type=Path)
    task.add_argument("--verify-apk", type=Path)
    args = parser.parse_args()
    try:
        if args.verify_apk:
            verify_apk(args.source_root, args.verify_apk)
            print("Verified fixed playback assets, wave bank and QuickJS binaries.")
        else:
            destination = stage(args.source_root, args.build_root)
            print(f"Staged fixed playback package: {destination}")
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Runtime staging or verification failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
