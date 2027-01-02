"""Build and select a verified Axum/PyO3 and Solid client generation.

The source is a detached worktree. Only the home checkout owns build outputs.
The service imports resolve_runtime before loading the native library.

``aoitalk-launcher`` (``apps/supervisor/src/launcher/verifier``) repeats
resolve_runtime in Rust before it starts main.py. Keep both in step:
``tests/test_native_verifier_parity.py`` fixes the outcomes this module
produces, and ``cargo test -p aoitalk-supervisor --test verifier_parity``
checks that Rust returns the same ones.
"""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
import time
from typing import Iterator, Mapping
from urllib.error import URLError
from urllib.parse import urlsplit


ROOT = Path(__file__).absolute().parents[1]
SCHEMA = "aoitalk-native-runtime/v1"
GENERATION = re.compile(r"[0-9a-f]{64}")
LIBRARY = {"win32": "aoitalk_native.dll", "darwin": "libaoitalk_native.dylib"}.get(
    sys.platform, "libaoitalk_native.so"
)
SOURCE_FILES = (
    "Cargo.toml",
    "Cargo.lock",
    "rust-toolchain.toml",
    "main.py",
    "scripts/build_native_runtime.py",
    "src/native_engine.py",
    "src/api/axum_host.py",
    "src/api/operation_schema.py",
    "src/api/public_base_path.py",
    "src/api/web_interface.py",
    "frontend/src/lib/api-types.gen.ts",
    "contracts/openapi/fastapi.json",
    "contracts/romaji.json",
    "shared/task-date-parser.ts",
    "shared/task-agent-assignees.ts",
    "shared/clip-ingest-settings.ts",
    # edition:personal begin sns
    "shared/cookie-management.ts",
    # edition:personal end sns
    # edition:personal begin voice
    "frontend/src/lib/irodori-tags/core.js",
    "frontend/src/lib/irodori-tags/tags.json",
    # edition:personal end voice
    "frontend/src/lib/pets/codex-pet.ts",
    "frontend/src/lib/pets/pet-archive.ts",
    "frontend/src/lib/pets/pet-interactions.ts",
    "frontend/src/lib/pets/pet-preferences.ts",
    "frontend/src/lib/pets/pet-renderer.ts",
    "frontend/src/lib/pets/pet-server-contract.ts",
    "frontend/src/lib/pets/pet-sound.ts",
    "frontend/src/lib/pets/pet-storage.ts",
)
SOURCE_TREES = (
    "crates/core",
    "crates/py",
    "apps/server",
    "apps/supervisor",
    "apps/web",
    "apps/browser",
    "src/api/operations",
    "src/security/handoff",
    "resources/chat-background",
    # edition:personal begin character
    "resources/seethrough-rig/runtime",
    # edition:personal end character
)
OPTIONAL_SOURCE_FILES = (
    # edition:personal begin character
    "resources/companion-front/lines.json",
    "resources/companion-front/lips.js",
    # edition:personal end character
    ".cargo/config.toml",
    ".cargo/config",
    "scripts/start_aoitalk_native.ps1",
    "scripts/start_native.py",
    "scripts/native_bins.py",
    "scripts/windows_supervisor.py",
    "src/service_manager/_native_runtime.py",
)
WEB_INPUTS = ("apps/web/", "resources/", "frontend/", "shared/")
# The Rust side of the checkout, which src/ calls directly.
RUST_INPUTS = ("Cargo.toml", "Cargo.lock", "rust-toolchain.toml", ".cargo", "crates/core", "crates/py", "apps/server")
EXCLUDED = {
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "coverage",
}
WEB_ENV = ("BROWSER_TITLE", "BROWSER_ICON", "BROWSER_BRANDING_ORIGINS")
ASSET_REFERENCE = re.compile(r"""["']((?:\./|assets/)[\w./-]+\.(?:css|js|wasm))["']""")


#: Touched when somebody restarts AoiTalk on purpose.
if __package__:
    from src.runtime_paths import HOME_ROOT
else:
    HOME_ROOT = ROOT
STOPPED = HOME_ROOT / "logs/maintenance/restart-stopped"


class BuildError(RuntimeError):
    """A runtime generation failed a precondition or an integrity check."""


@dataclass(frozen=True)
class NativeRuntime:
    generation: str
    library: Path
    static_dir: Path
    metadata: dict


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _file_digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _check_entry(path: Path) -> os.stat_result:
    status = path.lstat()
    if stat.S_ISLNK(status.st_mode) or getattr(status, "st_file_attributes", 0) & 0x400:
        raise BuildError(f"リンクされた入力・出力を利用できません。{path.name}")
    if not (stat.S_ISDIR(status.st_mode) or stat.S_ISREG(status.st_mode)):
        raise BuildError(f"通常ファイルまたはディレクトリが必要です。{path.name}")
    return status


def _safe(path: Path, *, create: bool = False) -> Path:
    """Walk before resolving. Never follow a junction in a build or release tree."""
    if not path.is_absolute() or ".." in path.parts:
        raise BuildError("正規化済みの絶対パスを指定してください。")
    cursor = Path(path.anchor)
    for part in path.parts[1:]:
        cursor /= part
        try:
            _check_entry(cursor)
        except FileNotFoundError:
            if not create:
                raise
            cursor.mkdir(exist_ok=True)
            _check_entry(cursor)
    return path


def _inventory(directory: Path, *, source: bool = False) -> dict[str, str]:
    files = {}

    def visit(folder: Path) -> None:
        for path in folder.iterdir():
            if source and path.name in EXCLUDED:
                continue
            info = _check_entry(path)
            if stat.S_ISDIR(info.st_mode):
                visit(path)
                continue
            filename = path.name.casefold()
            if (
                filename == ".env"
                or filename.startswith(".env.")
                or filename.endswith(".env")
            ):
                raise BuildError(
                    "環境ファイルはコンパイル対象ディレクトリの外で管理してください。"
                )
            if not source and filename.endswith(
                (".map", ".pem", ".p12", ".key", ".jks")
            ):
                raise BuildError(
                    "実行時に不要な機密情報やソースマップは配布できません。"
                )
            files[path.relative_to(directory).as_posix()] = _file_digest(path)

    visit(_safe(directory))
    return files


def _source_files(root: Path) -> dict[str, str]:
    """Hash actual build inputs, including additions outside an existing Git index."""
    inputs = {name: _file_digest(_safe(root / name)) for name in SOURCE_FILES}
    for name in OPTIONAL_SOURCE_FILES:
        if os.path.lexists(root / name):
            inputs[name] = _file_digest(_safe(root / name))
    for tree in SOURCE_TREES:
        for path, digest in _inventory(root / tree, source=True).items():
            inputs[f"{tree}/{path}"] = digest
    return inputs


def _source(root: Path) -> str:
    return _digest(_source_files(root))


def _abi() -> dict:
    return {
        "platform": sys.platform,
        "machine": platform.machine().lower(),
        "architecture": struct.calcsize("P") * 8,
        "python": sys.implementation.cache_tag,
        "soabi": sysconfig.get_config_var("SOABI"),
    }


def _public_settings(environ: Mapping[str, str]) -> dict:
    """Only the presentation contract is public. Never serialize os.environ."""

    def setting(name: str, alias: str, default: str = "") -> str:
        keys = (f"AOITALK_{name}", alias)
        raw = [environ[key] for key in keys if key in environ]
        if any(any(c in value for c in "\r\n\0") for value in raw):
            raise BuildError(f"公開設定の形式が不正です。{name}")
        values = {value.strip() for value in raw}
        if len(values) > 1:
            raise BuildError(f"公開設定が一致しません。{name}")
        value = next(iter(values), default)
        if len(value) > 4096:
            raise BuildError(f"公開設定の形式が不正です。{name}")
        return value

    selectors = [
        environ.get(name, "").strip().lower()
        for name in ("AOITALK_PROFILE", "AIVTUBER_ENV")
    ]
    profile = "enterprise" if "enterprise" in selectors else "personal"
    base = setting("PUBLIC_BASE_PATH", "NEXT_PUBLIC_BASE_PATH", "/at").removesuffix("/")
    if base not in ("", "/at"):
        raise BuildError("Web の公開パスが不正です。")
    port = setting("NEXT_PORT", "NEXT_PORT", "3002")
    if not re.fullmatch("[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise BuildError("Web のポートが不正です。")
    branding = {key: setting(key, f"NEXT_PUBLIC_{key}") for key in WEB_ENV}
    title, icon, origins = (branding[key] for key in WEB_ENV)
    if any(branding.values()):
        if not all(branding.values()) or len(title) > 256:
            raise BuildError("サイト名・アイコン・公開 origin を一式指定してください。")
        allowed = set()
        for item in origins.split(","):
            url = urlsplit(item)
            if (
                url.scheme not in {"https", "http"}
                or not url.hostname
                or url.username is not None
                or url.password is not None
                or url.query
                or url.fragment
                or url.path not in {"", "/"}
                or any(c.isspace() or c == "\\" for c in item)
            ):
                raise BuildError(
                    "公開 origin に資格情報・パス・クエリを含めることはできません。"
                )
            _ = url.port
            allowed.add((url.scheme, url.netloc))
        url = urlsplit(icon)
        if (
            (url.scheme, url.netloc) not in allowed
            or not url.path.startswith("/")
            or url.query
            or url.fragment
            or "\\" in icon
            or ".." in url.path.split("/")
        ):
            raise BuildError("アイコンは公開 origin の固定 URL で指定してください。")
    return {
        "profile": profile,
        "base_path": base,
        "port": int(port),
        "branding": branding,
    }


class _Document(HTMLParser):
    """Validate the entry and the chunk graph served on both / and /at/."""

    def __init__(self):
        super().__init__()
        self.entries: dict[str, list[str]] = {
            "icon": [],
            "stylesheet": [],
            "module": [],
        }

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "base":
            raise BuildError("配信パスを上書きする base 要素があります。")
        if tag == "script":
            if attributes.get("type") != "module":
                raise BuildError("Web にはモジュール形式のエントリが必要です。")
            self.entries["module"].append(attributes.get("src") or "")
        if tag == "link" and attributes.get("rel") in ("stylesheet", "icon"):
            self.entries[attributes["rel"]].append(attributes.get("href") or "")


def _check_web(client: Path, files: dict[str, str], settings: dict) -> None:
    def require(path: str) -> None:
        if "client/" + path not in files:
            raise BuildError(f"Web ビルドに参照先がありません。{path}")

    require("index.html")
    parser = _Document()
    parser.feed((client / "index.html").read_text(encoding="utf-8"))
    parser.close()
    for kind, refs in parser.entries.items():
        if not refs:
            raise BuildError(f"Web に必要な参照がありません。{kind}")
        for ref in refs:
            if kind == "icon":
                valid = ref == "./aoitalk.svg"
            else:
                suffix = ".js" if kind == "module" else ".css"
                valid = ref.startswith("./assets/") and ref.endswith(suffix)
            if not valid:
                raise BuildError("Web のエントリはビルドした相対 URL に限ります。")
            require(ref[2:])

    unchecked = set(settings["branding"].values()) - {""}
    for path in files:
        if not path.startswith("client/assets/"):
            continue
        if settings["profile"] == "enterprise" and Path(path).name.startswith(
            "personal-"
        ):
            raise BuildError("Enterprise に個人専用の画面が含まれています。")
        if not path.endswith(".js"):
            continue
        source = (client.parent / path).read_text(encoding="utf-8")
        for ref in ASSET_REFERENCE.findall(source):
            if ref.rsplit("/", 1)[-1].endswith("_bg.js"):
                continue  # wasm-bindgen import module name, not a file
            require("assets/" + ref[2:] if ref.startswith("./") else ref)
        unchecked = {
            value
            for value in unchecked
            if json.dumps(value, ensure_ascii=False)[1:-1] not in source
            and json.dumps(value)[1:-1] not in source
        }
    if unchecked:
        raise BuildError(
            "Web 成果物に Gateway の指定したブランド設定が反映されていません。"
        )


def _verify_name(value: object) -> str:
    if not isinstance(value, str) or not GENERATION.fullmatch(value):
        raise BuildError("ビルド世代の ID が不正です。")
    return value


def _store(root: Path) -> Path:
    return root / "cache" / "native-runtime"


def _json(path: Path) -> dict:
    checked = _safe(path)
    if checked.stat().st_size > 4 * 1024 * 1024:
        raise BuildError("世代管理ファイルの大きさが上限を超えています。")
    try:
        doc = json.loads(checked.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as error:
        raise BuildError("世代管理ファイルを読み取れません。") from error
    if not isinstance(doc, dict):
        raise BuildError("世代管理ファイルの形式が不正です。")
    return doc


def _pointer(root: Path) -> dict:
    path = _store(root) / "current.json"
    if not os.path.lexists(path):
        return {"current": None, "previous": None}
    data = _json(path)
    if set(data) != {"current", "previous"}:
        raise BuildError("現在の世代情報が不正です。")
    _verify_name(data["current"])
    if data["previous"] is not None:
        _verify_name(data["previous"])
    return data


def _inspect(folder: Path, name: str, settings: dict) -> NativeRuntime:
    metadata = _json(folder / "manifest.json")
    if metadata.get("schema") != SCHEMA or _digest(metadata) != name:
        raise BuildError("実行世代のマニフェストが一致しません。")
    if metadata.get("abi") != _abi():
        raise BuildError("OS または Python ABI がビルドと一致しません。")
    if metadata.get("public") != settings:
        raise BuildError(
            "プロファイル・公開パス・ポート・ブランド設定がビルドと一致しません。"
        )
    actual = _inventory(folder)
    actual.pop("manifest.json")
    if LIBRARY not in actual or metadata.get("files") != actual:
        raise BuildError("実行ライブラリまたは Web 成果物の内容が一致しません。")
    _check_web(folder / "client", actual, settings)
    return NativeRuntime(name, folder / LIBRARY, folder / "client", metadata)


def resolve_runtime(
    *,
    root: Path = ROOT,
    generation: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> NativeRuntime:
    """Validate immutable artifacts. The manifest names their source commit."""
    root = _safe(root)
    if generation is None:
        generation = _pointer(root)["current"]
    if generation is None:
        raise BuildError("使用するビルドが未選択です。")
    name = _verify_name(generation)
    settings = _public_settings(os.environ if environ is None else environ)
    selected = _inspect(_store(root) / "generations" / name, name, settings)
    if web_pointer(root, name).exists():
        inspect_web(root, selected, read_web(root, selected)["current"])
    return selected


@contextlib.contextmanager
def _switch_guard(root: Path) -> Iterator[None]:
    """An OS-owned lock serializes pointer reads and writes and dies with its holder."""
    folder = _safe(_store(root), create=True)
    path = folder / "switch.lock"
    if os.path.lexists(path):
        _check_entry(path)
    with path.open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


@contextlib.contextmanager
def pinned_runtime(
    *,
    root: Path = ROOT,
    environ: Mapping[str, str] | None = None,
) -> Iterator[NativeRuntime]:
    """Hold selection stable while the launcher creates the child, never while waiting for it."""
    root = _safe(root)
    with _switch_guard(root):
        yield resolve_runtime(root=root, environ=environ)


def _commit(
    root: Path, generation: str, old: dict, environ: Mapping[str, str] | None,
    *, previous: str | None,
) -> NativeRuntime:
    selected = resolve_runtime(
        root=root, generation=generation, environ=environ
    )
    if old["current"] == generation:
        return selected
    pointer = {
        "current": generation,
        "previous": None if previous is None else _verify_name(previous),
    }
    target = _store(root) / "current.json"
    if old["current"]:
        # Only retired assets cross a backend boundary, never the HTML or worker.
        retired = target.parent / "retired-web.json"
        now = int(time.time())
        try:
            history = _json(retired) if retired.exists() else {}
            history = {k: v for k, v in history.items() if type(v) is int and v > now}
        except (OSError, BuildError):
            history = {}
        history[old["current"]] = now + 7 * 86400
        atomic_json(retired, history)
    atomic_json(target, pointer)
    return selected


def atomic_json(target: Path, pointer: dict) -> None:
    tmp = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    try:
        with tmp:
            tmp.write(_canonical(pointer))
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, target)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


class PreparedActivation:
    """A single commit capability valid only while its lock is held."""

    def __init__(
        self,
        root: Path,
        selected: NativeRuntime,
        pointer: dict,
        env: Mapping[str, str] | None,
    ):
        self._root = root
        self._selected = selected
        self._old = pointer
        self._env = env
        self._open = True

    @property
    def generation(self) -> str:
        return self._selected.generation

    def commit(self, *, previous: str | None = None) -> NativeRuntime:
        return self.select(previous or self._old["current"])

    def select(self, previous: str | None) -> NativeRuntime:
        """Publish the pair. Rollback can discard a failed first candidate."""
        if not self._open:
            raise BuildError("世代選択の有効期間外です。")
        self._open = False
        if _pointer(self._root) != self._old:
            raise BuildError("世代選択が変更されています。")
        return _commit(self._root, self.generation, self._old, self._env, previous=previous)


@contextlib.contextmanager
def prepared_activation(
    generation: str | None = None,
    *,
    root: Path = ROOT,
    environ: Mapping[str, str] | None = None,
) -> Iterator[PreparedActivation]:
    """Pin the candidate before admission drain, commit only after successful stop."""
    root = _safe(root)
    with _switch_guard(root):
        pointer = _pointer(root)
        candidate = resolve_runtime(
            root=root, generation=generation, environ=environ
        )
        result = PreparedActivation(root, candidate, pointer, environ)
        try:
            yield result
        finally:
            result._open = False


def _run(root: Path, env: dict[str, str], args: list[str]) -> str:
    result = subprocess.run(
        args,
        cwd=root,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode != 0:
        # Never replay command output or arbitrary environment values.
        raise BuildError(
            f"{Path(args[0]).name} の実行に失敗しました。終了コード {result.returncode}"
        )
    return result.stdout.decode("utf-8", errors="replace").strip()


def rust_tools(root: Path, env: dict[str, str]) -> dict[str, str]:
    with (root / "rust-toolchain.toml").open("rb") as stream:
        channel = tomllib.load(stream)["toolchain"]["channel"]
    rust = _run(root, env, ["rustc", "-V"]).split()
    if len(rust) < 2 or rust[:2] != ["rustc", channel]:
        raise BuildError("指定の Rust toolchain が利用できません。")
    return {"rust": channel}


def check_toolchain(root: Path, env: dict[str, str]) -> dict[str, str]:
    return {**rust_tools(root, env), **web_tools(root, env)}


def web_tools(root: Path, env: dict[str, str]) -> dict[str, str]:
    web = root / "apps/web"
    package = _json(web / "package.json")
    manager = package["packageManager"]
    pnpm = "pnpm.cmd" if os.name == "nt" else "pnpm"
    version = _run(root, env, [pnpm, "--dir", "apps/web", "--version"])
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or f"pnpm@{version}" != manager:
        raise BuildError("packageManager で指定された pnpm を使用してください。")
    node = _run(root, env, ["node", "--version"])
    if not re.fullmatch(r"v\d+\.\d+\.\d+", node) or tuple(
        map(int, node[1:].split("."))
    ) < (22, 12, 0):
        raise BuildError("Node.js 22.12 以上を使用してください。")
    return {"node": node, "pnpm": version}


def _toolchain(
    root: Path, env: dict[str, str], *, home: Path, web_only=False
) -> dict[str, str]:
    tools = web_tools(root, env) if web_only else check_toolchain(root, env)
    web = root / "apps/web"
    package = _json(web / "package.json")
    # pnpm 12 may prepend a package-manager document before the installation lock.
    lock = (web / "pnpm-lock.yaml").read_text(encoding="utf-8").rsplit("\n---\n", 1)[-1]
    modules = web / "node_modules"
    # edition:personal begin dev
    if home != root:
        from scripts.runtime_snapshot import dependencies

        modules = dependencies(home, root, "web")
    # edition:personal end dev
    installed = _safe(modules / ".pnpm/lock.yaml")
    # edition境界コメントはEnterprise引き渡し用の目印で、pnpmが書く
    # インストール済みlockには含まれない。目印行だけ除いて比べる。
    def _without_edition_markers(text):
        return "\n".join(
            line for line in text.splitlines() if "edition:personal" not in line
        )
    if _without_edition_markers(installed.read_text(encoding="utf-8")) != _without_edition_markers(lock):
        raise BuildError(
            "Web 依存の lock が一致しません。"
        )
    _check_web_lock(package, lock)
    return tools


def _check_web_lock(package: dict, lock: str) -> None:
    # PyYAML is a project dependency. Do not import it in the launcher.
    import yaml

    try:
        importer = yaml.safe_load(lock)["importers"]["."]
        for group in ("dependencies", "devDependencies", "optionalDependencies"):
            declared = {
                name: spec["specifier"]
                for name, spec in importer.get(group, {}).items()
            }
            if declared != package.get(group, {}):
                raise BuildError("Web の依存宣言と lock が一致しません。")
    except (yaml.YAMLError, AttributeError, KeyError, TypeError) as error:
        raise BuildError("Web の lock を確認できません。") from error


def _child_environment(work: Path, target: Path, settings: dict) -> dict[str, str]:
    # Only process and SDK locations are inherited. In particular, do not
    # pass API credentials, VITE_* overrides, Rust flags or a Python import path.
    allow = {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "COMSPEC",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "CARGO_HOME",
        "RUSTUP_HOME",
        "CARGO_BUILD_JOBS",
        "PNPM_HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "INCLUDE",
        "LIB",
        "LIBPATH",
        "VCTOOLSINSTALLDIR",
        "VCINSTALLDIR",
        "WINDOWSSDKDIR",
        "WINDOWSSDKVERSION",
        "UNIVERSALCRTSDKDIR",
        "UCRTVERSION",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allow}
    # Preserve opt-in single-worker builds across the sanitized subprocess
    # boundary. Never import arbitrary flags or override a normal installation.
    for key in ("RAYON_NUM_THREADS", "GOMAXPROCS", "UV_THREADPOOL_SIZE"):
        if os.environ.get(key) == "1":
            env[key] = "1"
    env.update(
        {
            "TEMP": str(work),
            "TMP": str(work),
            "TMPDIR": str(work),
            "PYO3_PYTHON": sys.executable,
            "RUSTUP_AUTO_INSTALL": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
            "CARGO_TARGET_DIR": str(target),
            "AOITALK_WEB_OUT_DIR": str(work / "web"),
            "NODE_ENV": "production",
            "VITE_AOITALK_PROFILE": settings["profile"],
        }
    )
    env.update(
        {"VITE_AOITALK_" + key: value for key, value in settings["branding"].items()}
    )
    return env


_PROBE = """
from importlib import machinery, util
import sys
loader = machinery.ExtensionFileLoader("aoitalk_native", sys.argv[1])
spec = util.spec_from_loader(loader.name, loader)
module = util.module_from_spec(spec)
loader.exec_module(module)
for name in ("bind_http", "project_character", "prepare_character_analysis", "run_managed_browser", "workspace_schema"):
    if not callable(getattr(module, name, None)):
        raise RuntimeError("required native entry missing")
"""


def _rust_product(log: str, target: Path, workspace: Path) -> Path:
    """Use Cargo's actual product. A leftover library in target is not evidence of a build."""
    candidates = []
    for line in log.splitlines():
        if not line.startswith("{"):
            continue
        message = json.loads(line)
        if message.get("reason") != "compiler-artifact":
            continue
        if Path(message.get("manifest_path", "")) != workspace / "crates/py/Cargo.toml":
            continue
        if "cdylib" in message.get("target", {}).get("kind", []):
            candidates.extend(
                Path(name)
                for name in message["filenames"]
                if Path(name).name == LIBRARY
            )
    if len(candidates) != 1 or not candidates[0].is_relative_to(target):
        raise BuildError("Cargo の出力に対象の拡張ライブラリがありません。")
    return _safe(candidates[0])


def _step_aside(target: Path) -> None:
    """Windows replaces no library that a program has loaded, but it lets the file be renamed.

    A test run that uses the last build would otherwise stop every new one.
    """
    for folder in (target / "release", target / "release/deps"):
        for old in folder.glob(f"{LIBRARY}.in-use-*"):
            with contextlib.suppress(OSError):  # Still loaded. A later build removes it.
                old.unlink()
        library = folder / LIBRARY
        if not library.is_file():
            continue
        try:
            library.open("r+b").close()
        except PermissionError:
            aside = library.with_name(f"{LIBRARY}.in-use-{time.time_ns()}")
            library.rename(aside)
            shutil.copy2(aside, library)


def msvc_environment(root: Path, env: dict[str, str]) -> dict[str, str]:
    """Load the installed x64 build tools for this Cargo child only."""
    if os.name != "nt" or (env.get("LIB") and env.get("INCLUDE")):
        return env
    installer = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer"
    vswhere = installer / "vswhere.exe"
    if not vswhere.is_file():
        return env
    installation = _run(root, env, [
        str(vswhere), "-utf8", "-latest", "-products", "*",
        "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "-property", "installationPath",
    ])
    if not installation:
        return env
    vcvars = Path(installation) / "VC/Auxiliary/Build/vcvars64.bat"
    # Keep Windows paths out of the command itself. /u makes SET use UTF-16.
    result = subprocess.run(
        'cmd.exe /d /u /c call "%AOITALK_VCVARS%" >nul && set',
        executable=str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe"),
        cwd=root, env={**env, "AOITALK_VCVARS": str(vcvars)},
        stdin=subprocess.DEVNULL, capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise BuildError("Visual Studio のビルド環境を初期化できません。")
    updates = {}
    for line in result.stdout.decode("utf-16-le").splitlines():
        name, _, value = line.partition("=")
        if name.upper() in {"PATH", "LIB", "LIBPATH", "INCLUDE", "VCINSTALLDIR",
                            "VCTOOLSINSTALLDIR", "WINDOWSSDKDIR", "WINDOWSSDKVERSION",
                            "UNIVERSALCRTSDKDIR", "UCRTVERSION"}:
            updates[name.upper()] = value
    return {**env, **updates}


def _compile_rust(root: Path, env: dict[str, str], stage: Path) -> None:
    env = msvc_environment(root, env)
    if os.name == "nt":
        _step_aside(Path(env["CARGO_TARGET_DIR"]))
    log = _run(
        root,
        env,
        [
            "cargo",
            "build",
            "--message-format=json-render-diagnostics",
            "--release",
            "--locked",
            "--package",
            "aoitalk-py",
            "--manifest-path",
            str(root / "Cargo.toml"),
        ],
    )
    built = _rust_product(log, Path(env["CARGO_TARGET_DIR"]), root)
    shutil.copyfile(built, stage / LIBRARY)
    # Import once in an isolated child. A library from an incompatible Python
    # or CPU must never be selected, even if Cargo reported a successful build.
    _run(root, env, [sys.executable, "-I", "-B", "-c", _PROBE, str(stage / LIBRARY)])


def _compile(root: Path, env: dict[str, str], stage: Path) -> None:
    if not (stage / LIBRARY).exists():
        _compile_rust(root, env, stage)
    if not (stage / "client").exists():
        compile_web(root, env, stage)


def compile_web(root: Path, env: dict[str, str], stage: Path) -> None:
    # pnpm run re-links the cached installation to this worktree on Windows.
    # Run its pinned Vite binary without letting pnpm mutate shared modules.
    _run(root / "apps/web", env, ["node", "node_modules/vite/bin/vite.js", "build"])
    output = _safe(Path(env["AOITALK_WEB_OUT_DIR"]) / "client")
    output.rename(stage / "client")


def _checkout_area(root: Path, location: Path) -> Path:
    """Outputs may be under this checkout or its parent's owned temporary task."""
    if location.is_relative_to(root / "temp") or location == root / "target":
        return _safe(location, create=True)
    if (
        root.parent.parent.name == "temp"
        and (root.parent.parent.parent / ".git").exists()
        and location.is_relative_to(root.parent)
        and not location.is_relative_to(root)
        and location != root.parent
    ):
        return _safe(location, create=True)
    raise BuildError("中間生成物は対象リポジトリの専用一時領域に限定してください。")


def _revision(source: Path) -> str | None:
    if not (source / ".git").exists():
        return None
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    revision = _run(source, env, ["git", "rev-parse", "--verify", "HEAD"])
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise BuildError("ビルド元の Git revision が不正です。")
    return revision


def _reusable(
    root: Path, settings: dict, reuse: NativeRuntime | None
) -> tuple[NativeRuntime | None, dict]:
    """Only reuse bytes validated against their manifest and the target ABI."""
    name = reuse.generation if reuse else _pointer(root)["current"]
    if name:
        try:
            base = _inspect(_store(root) / "generations" / name, name, settings)
            current = read_web(root, base)["current"]
            if current == base.generation:
                # _inspect has already hashed and validated the bundled client.
                return base, {**base.metadata, "dir": base.static_dir}
            return base, inspect_web(root, base, current)
        except (BuildError, OSError, KeyError):
            # A different ABI or public configuration requires a fresh pair.
            pass
    return None, {}


def build(
    *,
    root: Path = ROOT,
    source: Path | None = None,
    scratch: Path | None = None,
    reuse: NativeRuntime | None = None,
    environ: Mapping[str, str] | None = None,
) -> NativeRuntime:
    """Read one fixed source. Stage in home and leave the serving selection alone."""
    root = _safe(root)
    source = _safe(source or root)
    environ = os.environ if environ is None else environ
    settings = _public_settings(environ)
    scratch = _checkout_area(root, scratch or root / "temp")
    target = _checkout_area(root, Path(environ.get("CARGO_TARGET_DIR") or root / "target"))
    revision = _revision(source)
    sources = _source_files(source)
    origin = _digest(sources)
    rust = _digest({
        path: sha for path, sha in sources.items()
        if path.startswith(RUST_INPUTS)
    })
    web = web_digest(sources)
    base, client = _reusable(root, settings, reuse)
    reuse_rust = base is not None and base.metadata.get("rust") == rust
    reuse_web = client.get("web") == web
    if (base and reuse_rust and reuse_web and base.metadata["revision"] == revision
            and base.metadata["source"] == origin):
        return base

    with tempfile.TemporaryDirectory(prefix="native-build-", dir=scratch) as directory:
        work = _safe(Path(directory))
        env = _child_environment(work, target, settings)
        stage = work / "candidate"
        stage.mkdir()
        tools = {}
        if base and reuse_rust:
            shutil.copyfile(base.library, stage / LIBRARY)
            tools.update({k: v for k, v in base.metadata["tools"].items() if k == "rust"})
        if reuse_web:
            shutil.copytree(client["dir"], stage / "client")
            tools.update({k: v for k, v in client["tools"].items() if k != "rust"})
            if not reuse_rust:
                tools.update(rust_tools(source, env))
        else:
            env["VITE_CACHE_DIR"] = str(_safe(root / "cache/vite", create=True))
            tools.update(_toolchain(source, env, home=root, web_only=reuse_rust))
        if not (reuse_rust and reuse_web):
            _compile(source, env, stage)
        files = _inventory(stage)
        if reuse_rust and files[LIBRARY] != base.metadata["files"][LIBRARY]:
            raise BuildError("再利用したネイティブライブラリが一致しません。")
        if reuse_web and (
            {k: v for k, v in files.items() if k.startswith("client/")}
            != {k: v for k, v in client["files"].items() if k.startswith("client/")}
        ):
            raise BuildError("再利用した Web が一致しません。")
        metadata = {
            "schema": SCHEMA,
            "source": origin,
            "backend": backend_digest(sources),
            "rust": rust,
            "web": web,
            "revision": revision,
            "abi": _abi(),
            "public": settings,
            "tools": tools,
            "files": files,
        }
        name = _digest(metadata)
        with _switch_guard(root):
            generations = _safe(_store(root) / "generations", create=True)
            # A past hot deployment for the very same build must not override
            # the requested commit. Leave its pointer intact for rollback.
            while web_pointer(root, name).exists():
                existing = _inspect(generations / name, name, settings)
                selected = read_web(root, existing)["current"]
                if inspect_web(root, existing, selected)["web"] == web:
                    return existing
                metadata["replaces_web"] = selected
                name = _digest(metadata)
            (stage / "manifest.json").write_bytes(_canonical(metadata))
            _inspect(stage, name, settings)
            path = generations / name
            if not os.path.lexists(path):
                stage.rename(path)
            return resolve_runtime(root=root, generation=name, environ=environ)


def web_input(path: str) -> bool:
    return path.startswith(WEB_INPUTS)


def backend_digest(sources: dict) -> str:
    return _digest({p: h for p, h in sources.items() if not web_input(p)})


def web_digest(sources: dict) -> str:
    return _digest(
        {p: h for p, h in sources.items() if web_input(p) or p.startswith("contracts/")}
    )


def web_pointer(root: Path, generation: str) -> Path:
    return _store(root) / f"web-{_verify_name(generation)}.json"


def current_base(root: Path, settings: dict) -> NativeRuntime:
    name = _verify_name(_pointer(root)["current"])
    return _inspect(_store(root) / "generations" / name, name, settings)


def read_web(root: Path, base: NativeRuntime) -> dict:
    path = web_pointer(root, base.generation)
    if not os.path.lexists(path):
        return {
            "current": base.generation,
            "history": {},
            "previous": None,
            "accepted_source": base.metadata["source"],
        }
    data = _json(path)
    _verify_name(data["current"])
    _verify_name(data["accepted_source"])
    for name, expires in data["history"].items():
        _verify_name(name)
        if type(expires) is not int:
            raise BuildError("Web 保持期限が不正です。")
    return data


def inspect_web(root: Path, base: NativeRuntime, name: str) -> dict:
    if _verify_name(name) == base.generation:
        meta = base.metadata
        client = base.static_dir
    else:
        folder = _store(root) / "web" / name
        meta = _json(folder / "manifest.json")
        if (
            _digest(meta) != name
            or meta["base"] != base.generation
            or meta["public"] != base.metadata["public"]
        ):
            raise BuildError("Web 世代の配備先が一致しません。")
        client = folder / "client"
    files = {"client/" + k: v for k, v in _inventory(client).items()}
    if files != {k: v for k, v in meta["files"].items() if k.startswith("client/")}:
        raise BuildError("Web ファイルがマニフェストと一致しません。")
    _check_web(client, files, meta["public"])
    return {**meta, "dir": client}


OTHER_BACKEND = "バックエンドまたはAPI契約が変わりました。全体更新が必要です。"


def build_web(
    root: Path, environ: Mapping[str, str], *, source: Path | None = None
) -> str:
    settings = _public_settings(environ)
    base = current_base(root, settings)
    source = _safe(source or root)
    sources = _source_files(source)
    if backend_digest(sources) != base.metadata.get("backend"):
        raise BuildError(OTHER_BACKEND)
    current = read_web(root, base)["current"]
    if inspect_web(root, base, current)["web"] == web_digest(sources):
        return current
    revision = _revision(source)
    with tempfile.TemporaryDirectory(
        prefix="web-build-", dir=_checkout_area(root, root / "temp")
    ) as tmp:
        work = Path(tmp)
        env = _child_environment(work, work / "target", settings)
        env["VITE_CACHE_DIR"] = str(_safe(root / "cache/vite", create=True))
        tools = _toolchain(source, env, home=root, web_only=True)
        stage = work / "candidate"
        stage.mkdir()
        compile_web(source, env, stage)
        # Make the deployed input fingerprint observable even for identical Vite chunks.
        with (stage / "client/index.html").open("ab") as html:
            html.write(f"\n<!-- aoitalk-web {web_digest(sources)} -->\n".encode())
        files = _inventory(stage)
        _check_web(stage / "client", files, settings)
        meta = {
            "base": base.generation,
            "revision": revision,
            "source": _digest(sources),
            "web": web_digest(sources),
            "tools": tools,
            "public": settings,
            "files": files,
        }
        name = _digest(meta)
        (stage / "manifest.json").write_bytes(_canonical(meta))
        with _switch_guard(root):
            dest = _safe(_store(root) / "web", create=True) / name
            if not os.path.lexists(dest):
                stage.rename(dest)
            inspect_web(root, base, name)
        return name


WEB_PROBE_TIMEOUT = 60.0
WEB_PROBE_INTERVAL = 2.0


class WebProbePending(BuildError):
    """The web server is still serving the previous generation right after a switch."""


def _retryable_probe_error(error: Exception) -> bool:
    return isinstance(error, (TimeoutError, WebProbePending)) or (
        isinstance(error, URLError) and isinstance(error.reason, TimeoutError)
    )


def _wait_probe(
    probe,
    base: str,
    name: str,
    *,
    timeout: float | None = None,
    interval: float | None = None,
) -> None:
    limit = WEB_PROBE_TIMEOUT if timeout is None else timeout
    step = WEB_PROBE_INTERVAL if interval is None else interval
    deadline = time.monotonic() + max(0.0, limit)
    while True:
        try:
            probe(base, name)
            return
        except Exception as error:
            if not _retryable_probe_error(error):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(max(0.0, step), remaining))


def switch_web(
    root: Path, environ: Mapping[str, str], name: str | None, probe,
    *, source: Path | None = None,
) -> str:
    """Commit under the same lock as restart. Restore even on an interrupted probe."""
    with _switch_guard(root):
        base = current_base(root, _public_settings(environ))
        old = read_web(root, base)
        rollback = name is None
        name = _verify_name(old["previous"] if rollback else name)
        candidate = inspect_web(root, base, name)
        expected = old["accepted_source"] if rollback else candidate["source"]
        if not rollback and _source(source or root) != expected:
            raise BuildError("切替対象とビルド元のコミットが一致しません。")
        probe(base.generation, old["current"])
        if old["current"] == name:
            return name
        now = int(time.time())
        history = {k: v for k, v in old["history"].items() if v > now and k != name}
        history[old["current"]] = now + 7 * 86400
        path = web_pointer(root, base.generation)
        existed = path.exists()
        atomic_json(
            path,
            {
                "current": name,
                "previous": old["current"],
                "history": history,
                "accepted_source": expected,
            },
        )
        try:
            _wait_probe(probe, base.generation, name)
        except BaseException:
            if existed or old["accepted_source"] != expected:
                atomic_json(path, {**old, "accepted_source": expected})
            else:
                path.unlink()
            probe(base.generation, old["current"])
            raise
        return name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify", help="候補または現行世代を検証").add_argument(
        "generation", nargs="?"
    )
    commands.add_parser("status", help="選択中の世代と直前の世代を表示（検証なし）")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            print(json.dumps(_pointer(ROOT), sort_keys=True))
            return 0
        runtime = resolve_runtime(generation=args.generation)
        print(
            json.dumps(
                {
                    "generation": runtime.generation,
                    "library": str(runtime.library),
                    "static_dir": str(runtime.static_dir),
                    "revision": runtime.metadata["revision"],
                    "source": runtime.metadata["source"],
                },
                sort_keys=True,
            )
        )
        return 0
    except (OSError, KeyError, ValueError, BuildError) as error:
        reason = str(error) if isinstance(error, BuildError) else type(error).__name__
        print(f"実行世代の処理に失敗しました。{reason}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
