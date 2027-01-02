"""Content-addressed Linux/amd64 build inputs for Rust and the two pnpm apps.

The producer, offline validator and Docker build all read the same source
locks. No user npm configuration, registry URL or git source is accepted.
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

sys.dont_write_bytecode = True

# xz_hash values from the Rust stable channel manifest, 2026-11-27.
RUST_VERSION = "1.100.1"
RUST_HOST = "x86_64-unknown-linux-gnu"
TOOLCHAIN = {
    "cargo": "f0a81f7ea2e3238e85fadb3b9f5bc03111ed368697a04dd350567f6ed836d638",
    "rustc": "e8e8f0a79da23a7526aea34f2da59e96ea8f51e4ef5e5a3831f71f41e63a495e",
    "rust-std": "27c6ff8ce7d6a968dc98c74e0c214a92a1e7b61d7c2b027189040bc649a4bdc1",
}
RUST_REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
PNPM_LOCK = "apps/web/pnpm-lock.yaml"
NPM_LOCKS = (PNPM_LOCK, "apps/browser/pnpm-lock.yaml")
NPM_TIMES = "npm-cache/registry-times.json"
LOCKS = ("Cargo.lock", "rust-toolchain.toml", *NPM_LOCKS)
BOUND_INPUTS = LOCKS + (
    "Cargo.toml",
    "apps/server/Cargo.toml",
    "crates/core/Cargo.toml",
    "crates/py/Cargo.toml",
    "apps/web/package.json",
    "apps/web/pnpm-workspace.yaml",
    "apps/browser/package.json",
    "deploy/enterprise/native_inputs.py",
    "deploy/enterprise/native_image.py",
)
ARCHIVE_LIMIT = 512 * 1024 * 1024
NPM_NAME = r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*"
VERSION = r"[0-9][A-Za-z0-9.+_-]*"


def digest(path: Path, algorithm: str = "sha256") -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or linked build input: {path.name}")
    checksum = hashlib.new(algorithm)
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


@dataclasses.dataclass(frozen=True)
class Asset:
    kind: str
    name: str
    url: str
    checksum: str

    @property
    def relative(self) -> str:
        if self.kind == "npm":
            return f"npm-cache/tarballs/{self.checksum}.tgz"
        return f"native-rust/{self.kind}/{self.name}"

    @property
    def algorithm(self) -> str:
        return "sha512" if self.kind == "npm" else "sha256"

    def validate(self, file: Path) -> None:
        if (
            file.stat().st_size > ARCHIVE_LIMIT
            or digest(file, self.algorithm) != self.checksum
        ):
            raise ValueError(f"Native build input hash mismatch: {self.name}")


def _npm(source: Path, lock: str, *, platform_only: bool = True):
    """Read the pinned v9 registry-record subset. Reject unsupported formats."""
    text = (source / lock).read_text(encoding="utf-8")
    text = re.sub(r"(?m)^[ \t]*#.*\n", "", text)  # 注記行は登録内容ではない
    sections = re.findall(r"(?ms)^packages:\n(.*?)^snapshots:\s*$", text)
    if not sections or len(sections) != text.count("\npackages:\n"):
        raise ValueError("Missing pnpm packages")
    for section in sections:
        for row in re.split(r"(?m)(?=^  \S)", section):
            if not row.strip():
                continue
            first = row.splitlines()[0]
            identity = re.fullmatch(rf"  '?({NPM_NAME})@({VERSION})'?:", first)
            checks = re.findall(
                r"(?m)^    resolution: \{integrity: sha512-([A-Za-z0-9+/]{86}==)\}$",
                row,
            )
            if not identity or len(checks) != 1 or row.count("    resolution:") != 1:
                raise ValueError(
                    "Only integrity-bound pnpm registry tarballs are supported"
                )
            exclude = False
            for key, target in (("cpu", "x64"), ("os", "linux"), ("libc", "glibc")):
                restrictions = re.findall(rf"(?m)^    {key}: (.*)$", row)
                if not restrictions:
                    continue
                if len(restrictions) != 1 or not re.fullmatch(
                    r"\[[A-Za-z0-9, _-]+]", restrictions[0]
                ):
                    raise ValueError(f"Unsupported pnpm {key} policy")
                if target not in (v.strip() for v in restrictions[0][1:-1].split(",")):
                    exclude = True
            if exclude and platform_only:
                continue
            name, version = identity.groups()
            integrity = base64.b64decode(checks[0], validate=True)
            if base64.b64encode(integrity).decode() != checks[0]:
                raise ValueError("Noncanonical npm integrity")
            tarball = f"{name.rsplit('/', 1)[-1]}-{version}.tgz"
            yield Asset(
                "npm",
                f"{name}@{version}",
                f"https://registry.npmjs.org/{name}/-/{tarball}",
                integrity.hex(),
            )


def _host_locks(toolchain: str, lock: str) -> tuple[str, list[dict[str, str]]]:
    """Fail closed on anything outside the generated Cargo v4 subset on Python 3.10.

    Target-side offline verification runs before Docker is available. The
    producer and the application keep using Python 3.12 and its TOML reader.
    """
    channel = re.fullmatch(
        r'\[toolchain\]\nchannel = "(\d+\.\d+\.\d+)"\n'
        r'profile = "minimal"\ncomponents = \["clippy", "rustfmt"\]\n?',
        toolchain,
    )
    header, *entries = lock.split("[[package]]\n")
    if (
        not channel
        or not entries
        or not re.fullmatch(r"(?:#[^\n]*\n)*version = 4\n\n", header)
    ):
        raise ValueError("Unsupported target-side Rust lock format")
    package = re.compile(
        rf'name = "([A-Za-z0-9_-]+)"\nversion = "({VERSION})"\n'
        rf'(?:source = "({re.escape(RUST_REGISTRY)})"\nchecksum = "([a-f0-9]{{64}})"\n)?'
        r'(?:dependencies = \[\n(?: "[A-Za-z0-9._+ -]+",\n)*\]\n)?\n?'
    )
    rows = []
    for entry in entries:
        match = package.fullmatch(entry)
        if not match:
            raise ValueError("Unsupported or incomplete Cargo package record")
        name, version, source, checksum = match.groups()
        row = {"name": name, "version": version}
        if source:
            row.update(source=source, checksum=checksum)
        rows.append(row)
    return channel[1], rows


def _rust_locks(source: Path) -> tuple[str, list[dict]]:
    toolchain = (source / "rust-toolchain.toml").read_text(encoding="utf-8")
    lock = (source / "Cargo.lock").read_text(encoding="utf-8")
    if sys.version_info < (3, 11):
        return _host_locks(toolchain, lock)
    import tomllib

    return tomllib.loads(toolchain)["toolchain"]["channel"], tomllib.loads(lock)[
        "package"
    ]


def inventory(source: Path) -> list[Asset]:
    version, packages = _rust_locks(source)
    if version != RUST_VERSION:
        raise ValueError(
            "Update authenticated Linux toolchain hashes before switching Rust"
        )
    rows = {}
    for component, checksum in TOOLCHAIN.items():
        name = f"{component}-{version}-{RUST_HOST}.tar.xz"
        value = Asset(
            "toolchain",
            name,
            f"https://static.rust-lang.org/dist/2026-11-27/{name}",
            checksum,
        )
        rows[value.relative] = value
    for crate in packages:
        if "source" not in crate:
            continue
        name, version, checksum = (
            crate["name"],
            crate["version"],
            crate.get("checksum", ""),
        )
        if (
            crate["source"] != RUST_REGISTRY
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", name)
            or not re.fullmatch(VERSION, version)
            or not re.fullmatch("[0-9a-f]{64}", checksum)
        ):
            raise ValueError(
                "Cargo dependencies must be checksummed crates.io archives"
            )
        archive = f"{name}-{version}.crate"
        value = Asset(
            "crate",
            archive,
            f"https://static.crates.io/crates/{name}/{archive}",
            checksum,
        )
        if value.relative in rows:
            raise ValueError("Repeated Cargo input")
        rows[value.relative] = value
    for lock in NPM_LOCKS:
        for value in _npm(source, lock):
            if rows.setdefault(value.relative, value) != value:
                raise ValueError("Ambiguous pnpm archive identity")
    return list(rows.values())


def validate(source: Path, root: Path) -> list[Asset]:
    rows = inventory(source)
    expected = {row.relative for row in rows} | {NPM_TIMES}
    observed = set()
    for folder in ("npm-cache", "native-rust"):
        directory = root / folder
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"Missing {folder} build inputs")
        for path in directory.rglob("*"):
            if path.is_symlink() or (not path.is_dir() and not path.is_file()):
                raise ValueError("Native build input is not a regular file")
            if path.is_file():
                observed.add(path.relative_to(root).as_posix())
    if observed != expected:
        raise ValueError("Native input inventory has missing or unexpected archives")
    for row in rows:
        row.validate(root / row.relative)
    _read_times(source, root / NPM_TIMES)
    return rows


class _SameRegistry(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        before, after = urlsplit(req.full_url), urlsplit(newurl)
        if after.scheme != "https" or before.netloc != after.netloc:
            raise ValueError("Unexpected package registry redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _npm_packages(source: Path) -> dict[str, dict[str, Asset]]:
    # pnpm enforces release age on the entire lockfile, including optional
    # packages that cannot be installed on this platform.
    packages = {}
    for lock in NPM_LOCKS:
        for asset in _npm(source, lock, platform_only=False):
            name, version = asset.name.rsplit("@", 1)
            if packages.setdefault(name, {}).setdefault(version, asset) != asset:
                raise ValueError("Conflicting locked npm versions")
    return packages


def _integrity(asset: Asset) -> str:
    return "sha512-" + base64.b64encode(bytes.fromhex(asset.checksum)).decode()


def _read_times(source: Path, path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024**2:
        raise ValueError("Missing or invalid npm release metadata")
    times = json.loads(path.read_text(encoding="utf-8"))
    ids = {
        asset.name
        for versions in _npm_packages(source).values()
        for asset in versions.values()
    }
    if not isinstance(times, dict) or set(times) != ids:
        raise ValueError("npm release metadata does not cover the locks")
    for value in times.values():
        if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value
        ):
            raise ValueError("Invalid npm publication time")
        datetime.strptime(
            value, "%Y-%m-%dT%H:%M:%S.%fZ" if "." in value else "%Y-%m-%dT%H:%M:%SZ"
        )
    return times


def _collect_times(item: tuple[str, dict[str, Asset]]) -> dict[str, str]:
    name, versions = item
    url = "https://registry.npmjs.org/" + quote(name, safe="@")
    # Only retain publication timestamps from official registry entries
    # whose content agrees with the reviewed lockfile. No registry-supplied
    # tarball URL, tags or scripts are passed on to the offline installer.
    with build_opener(_SameRegistry()).open(url, timeout=90) as response:
        limit = 64 * 1024**2
        body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("npm metadata exceeded size bound")
    registry = json.loads(body)
    if registry["name"] != name:
        raise ValueError("npm registry name mismatch")
    times = {}
    for version, asset in versions.items():
        record = registry["versions"][version]
        if record["dist"]["integrity"] != _integrity(asset):
            raise ValueError("npm release integrity disagrees with lock")
        times[asset.name] = registry["time"][version]
    return times


def acquire(
    source: Path,
    root: Path,
    *,
    offline: Path | None = None,
    npm_cache: Path | None = None,
) -> None:
    def collect(item: Asset):
        output = root / item.relative
        output.parent.mkdir(parents=True, exist_ok=True)
        if offline is not None or (npm_cache is not None and item.kind == "npm"):
            path = (
                offline / item.relative
                if offline is not None
                else npm_cache / "tarballs" / output.name
            )
            item.validate(path)
            with path.open("rb") as stream, output.open("xb") as dest:
                shutil.copyfileobj(stream, dest)
        else:
            request = build_opener(_SameRegistry())
            with (
                request.open(item.url, timeout=90) as stream,
                output.open("xb") as dest,
            ):
                total = 0
                while block := stream.read(1024 * 1024):
                    total += len(block)
                    if total > ARCHIVE_LIMIT:
                        raise ValueError("Native build archive exceeded size bound")
                    dest.write(block)
        item.validate(output)

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(collect, inventory(source)))
        if offline is not None or npm_cache is not None:
            path = (
                offline / NPM_TIMES
                if offline is not None
                else npm_cache / Path(NPM_TIMES).name
            )
            times = _read_times(source, path)
        else:
            times = {}
            for partial in pool.map(_collect_times, _npm_packages(source).items()):
                times.update(partial)
        with (root / NPM_TIMES).open("x", encoding="utf-8") as output:
            json.dump(times, output, sort_keys=True, separators=(",", ":"))
    validate(source, root)


def _vendor(rows: list[Asset], root: Path, home: Path) -> Path:
    """Install only hash-pinned compilers; Cargo has no registry or git access."""
    toolchain = home / "toolchain"
    vendor = home / "vendor"
    vendor.mkdir()
    for row in rows:
        archive = root / row.relative
        if row.kind == "toolchain":
            with tarfile.open(archive, "r:xz") as package:
                package.extractall(home, filter="data")
            setup = home / row.name.removesuffix(".tar.xz") / "install.sh"
            subprocess.run(
                ["bash", str(setup), f"--prefix={toolchain}", "--disable-ldconfig"],
                check=True,
            )
        elif row.kind == "crate":
            directory = vendor / row.name.removesuffix(".crate")
            with tarfile.open(archive, "r:gz") as package:
                for member in package:
                    parts = Path(member.name).parts
                    if (
                        not parts
                        or parts[0] != directory.name
                        or ".." in parts
                        or not (member.isfile() or member.isdir())
                    ):
                        raise ValueError("Invalid Cargo package entry")
                    package.extract(member, vendor, filter="data")
            if not (directory / "Cargo.toml").is_file():
                raise ValueError("Cargo package has no manifest")
            checksum = directory / ".cargo-checksum.json"
            checksums = {
                path.relative_to(directory).as_posix(): digest(path)
                for path in directory.rglob("*")
                if path.is_file() and path != checksum
            }
            checksum.write_text(
                json.dumps(
                    {"package": row.checksum, "files": checksums}, sort_keys=True
                ),
                encoding="utf-8",
            )
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="vendor"\n[source.vendor]\ndirectory='
        + json.dumps(str(vendor))
        + "\n",
        encoding="utf-8",
    )
    return toolchain / "bin"


def _pnpm(source: Path, rows: list[Asset], root: Path, home: Path) -> Path:
    identity = json.loads(
        (source / "apps/web/package.json").read_text(encoding="utf-8")
    )["packageManager"]
    if not re.fullmatch(r"pnpm@\d+\.\d+\.\d+", identity):
        raise ValueError("pnpm version must be pinned")
    name = "@pnpm/exe.linux-x64@" + identity.split("@")[1]
    binaries = [r for r in rows if r.name == name]
    if len(binaries) != 1:
        raise ValueError("Missing pinned Linux pnpm")
    path = home / "bin" / "pnpm"
    path.parent.mkdir()
    with tarfile.open(root / binaries[0].relative, "r:gz") as package:
        item = package.getmember("package/pnpm")
        if not item.isfile():
            raise ValueError("Non-regular pnpm executable")
        with package.extractfile(item) as stream, path.open("xb") as dest:
            shutil.copyfileobj(stream, dest)
    path.chmod(0o755)
    if (
        subprocess.check_output([str(path), "--version"], cwd=home, text=True).strip()
        != identity.split("@")[1]
    ):
        raise ValueError("pnpm executable version mismatch")
    return path


def _install_web(
    source: Path, rows: list[Asset], root: Path, home: Path, env: dict[str, str]
) -> None:
    """Hydrate pnpm from a loopback-only immutable tarball index inside --network=none."""
    archives = {
        urlsplit(row.url).path: root / row.relative for row in rows if row.kind == "npm"
    }
    binary = _pnpm(source, rows, root, home)
    packages = _npm_packages(source)
    times = _read_times(source, root / NPM_TIMES)

    class Mirror(BaseHTTPRequestHandler):
        def do_GET(self):
            resource = unquote(self.path)
            name = resource.removeprefix("/")
            if name in packages:
                records = packages[name]
                data = json.dumps(
                    {
                        "name": name,
                        "dist-tags": {},
                        "versions": {
                            version: {
                                "name": name,
                                "version": version,
                                "dist": {
                                    "integrity": _integrity(asset),
                                    "tarball": registry.rstrip("/")
                                    + urlsplit(asset.url).path,
                                },
                            }
                            for version, asset in records.items()
                        },
                        "time": {v: times[a.name] for v, a in records.items()},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            path = archives.get(resource)
            if path is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(path.stat().st_size))
            self.end_headers()
            with path.open("rb") as body:
                shutil.copyfileobj(body, self.wfile)

        def log_message(self, *args):
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Mirror) as mirror:
        thread = threading.Thread(target=mirror.serve_forever, daemon=True)
        thread.start()
        try:
            registry = f"http://127.0.0.1:{mirror.server_port}/"
            for app in ("web", "browser"):
                cwd = source / "apps" / app
                options = [
                    str(binary),
                    "--registry=" + registry,
                    "--store-dir",
                    str(home / "store"),
                ]
                subprocess.run(
                    [*options, "fetch", "--ignore-pnpmfile"],
                    env=env,
                    cwd=cwd,
                    check=True,
                )
                subprocess.run(
                    [
                        *options,
                        "install",
                        "--offline",
                        "--frozen-lockfile",
                        "--ignore-scripts",
                        "--ignore-pnpmfile",
                    ],
                    env=env,
                    cwd=cwd,
                    check=True,
                )
        finally:
            mirror.shutdown()
            thread.join()


def compile_release(source: Path, root: Path, release: Path) -> None:
    import platform

    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise ValueError("Enterprise build requires Linux x86_64")
    rows = validate(source, root)
    release.mkdir()
    with tempfile.TemporaryDirectory(prefix="native-") as raw:
        home = Path(raw)
        tools = _vendor(rows, root, home)
        env = {
            "HOME": str(home),
            "PATH": f"{tools}:{home / 'bin'}:/usr/local/bin:/usr/bin:/bin",
            "CARGO_HOME": str(home),
            "CARGO_TARGET_DIR": str(home / "target"),
            "PYO3_PYTHON": sys.executable,
            "CARGO_NET_OFFLINE": "true",
            "AOITALK_PROFILE": "enterprise",
            "VITE_AOITALK_PROFILE": "enterprise",
            "AOITALK_WEB_OUT_DIR": str(home / "web"),
            "VITE_CACHE_DIR": str(home / "vite"),
            "LANG": "C.UTF-8",
            "CI": "true",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        subprocess.run(
            ["cargo", "build", "--release", "--frozen", "--package", "aoitalk-py"],
            env=env,
            cwd=source,
            check=True,
        )
        library = "libaoitalk_native.so"
        shutil.copyfile(home / "target/release" / library, release / library)
        _install_web(source, rows, root, home, env)
        subprocess.run(
            ["pnpm", "run", "build"], env=env, cwd=source / "apps/web", check=True
        )
        shutil.copytree(home / "web/client", release / "client")
    from native_image import seal

    seal(release, source)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("collect", "prepare", "build"))
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--offline", type=Path)
    parser.add_argument("--npm-cache", type=Path)
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error("Enterprise producer and image build require Python 3.12 or newer")
    if args.action == "build":
        if args.release is None:
            parser.error("--release is required")
        compile_release(args.source, args.root, args.release)
        return 0
    acquire(args.source, args.root, offline=args.offline, npm_cache=args.npm_cache)
    if args.action == "collect":
        document = {
            "npm": {
                "cache": "npm-cache",
                "offline": True,
                "package_lock_sha256": digest(args.source / PNPM_LOCK),
            }
        }
        (args.root / "npm-collection.json").write_text(
            json.dumps(document), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
