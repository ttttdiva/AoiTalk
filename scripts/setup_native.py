"""Prepare the native application on explicit setup, never on ordinary startup."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).absolute().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts import build_native_runtime as runtime, native_bins  # noqa: E402

WINDOWS = os.name == "nt"
PNPM = "pnpm.cmd" if WINDOWS else "pnpm"
PUBLIC = {
    "AOITALK_BROWSER_TITLE", "AOITALK_BROWSER_ICON", "AOITALK_BROWSER_BRANDING_ORIGINS",
    "AOITALK_PUBLIC_BASE_PATH", "AOITALK_NEXT_PORT", "NEXT_PUBLIC_BROWSER_TITLE",
    "NEXT_PUBLIC_BROWSER_ICON", "NEXT_PUBLIC_BROWSER_BRANDING_ORIGINS",
    "NEXT_PUBLIC_BASE_PATH", "NEXT_PORT",
}
PROFILE = {"AOITALK_PROFILE", "AIVTUBER_ENV"}
TOOLS = {
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
    "TEMP", "TMP", "TMPDIR", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE",
    "CARGO_HOME", "RUSTUP_HOME", "PNPM_HOME", "COREPACK_HOME", "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME", "XDG_DATA_HOME", "LANG", "LC_ALL", "LD_LIBRARY_PATH",
    "PLAYWRIGHT_BROWSERS_PATH", "PLAYWRIGHT_DOWNLOAD_HOST", "PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
    "NPM_CONFIG_USERCONFIG", "NPM_CONFIG_REGISTRY",
}


class SetupError(RuntimeError):
    """A message suitable for the terminal, without child output or credentials."""


def _run(root: Path, env: dict[str, str], label: str, *command: str) -> str:
    print(f"[setup] {label}", file=sys.stderr, flush=True)
    try:
        result = subprocess.run(
            command, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise SetupError(f"{label}に必要な {Path(command[0]).name} を起動できません。") from exc
    if result.returncode:
        raise SetupError(f"{label}に失敗しました。終了コード {result.returncode}")
    return result.stdout.decode("utf-8", errors="replace").strip()


def _tools(environ: Mapping[str, str]) -> dict[str, str]:
    result = {k: v for k, v in environ.items() if k.upper() in TOOLS}
    result.update(
        RUSTUP_AUTO_INSTALL="0", COREPACK_ENABLE_AUTO_PIN="0", COREPACK_ENABLE_NETWORK="0",
        PLAYWRIGHT_SKIP_BROWSER_GC="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
    )
    return result


def _physical(root: Path, name: str, *, directory: bool = False, optional: bool = False) -> Path:
    path = root / name
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or part.is_junction():
            raise SetupError(f"セットアップ対象にリンクを使用できません。{name}")
    if optional and not path.exists():
        return path
    if not (path.is_dir() if directory else path.is_file()):
        raise SetupError(f"必要なセットアップ入力がありません。{name}")
    return path


def _python(root: Path) -> Path:
    return root / "venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def preflight(root: Path, env: dict[str, str]) -> None:
    """Read-only checks run before venv, package or database changes."""
    if sys.version_info < (3, 12):
        raise SetupError("Python 3.12 以上が必要です。")
    for file in (
        "Cargo.toml", "Cargo.lock", "rust-toolchain.toml", "pyproject.toml", "main.py",
        "scripts/init_db_schema.py", "scripts/build_native_runtime.py", "scripts/python_312_gate.py",
        "scripts/setup_embeddinggemma2_worker.py", "frontend/src/lib/api-types.gen.ts",
        "contracts/openapi/fastapi.json",
        "apps/web/package.json", "apps/web/pnpm-lock.yaml", "apps/web/pnpm-workspace.yaml",
        "apps/browser/package.json", "apps/browser/pnpm-lock.yaml",
        "apps/browser/worker.mjs", "apps/browser/network.mjs",
    ):
        _physical(root, file)
    for directory in ("temp", "cache/native-runtime", "target", "apps/browser/node_modules",
                      "apps/web/node_modules", "venv"):
        _physical(root, directory, directory=True, optional=True)
    _physical(root, ".env", optional=True)
    python = _python(root)
    if (root / "venv").is_dir() and not python.is_file():
        raise SetupError("既存の venv が不完全です。環境を確認してください。自動削除は行いません。")
    tools = runtime.check_toolchain(root, env)
    if not tools["pnpm"].startswith("12."):
        raise SetupError("apps/web/package.json 指定の pnpm 12 が必要です。")
    _run(root, env, "Cargo の確認", "cargo", "--version")
    browser_pnpm = _run(root, env, "Jev 用 pnpm の確認", PNPM, "--dir", "apps/browser", "--version")
    if browser_pnpm != tools["pnpm"]:
        raise SetupError("Jev と Web に同一の pnpm を使用してください。")
    if (root / ".git").exists():
        _run(root, env, "Git の確認", "git", "rev-parse", "--verify", "HEAD")
    print(f'[setup] Rust {tools["rust"]} / Node.js {tools["node"]} / pnpm {tools["pnpm"]}')


def _supervisor(root: Path, env: dict[str, str]) -> dict[str, str]:
    if not WINDOWS:
        return {}
    # edition:personal begin dev
    from scripts import windows_supervisor

    if not windows_supervisor.CONFIG.is_file():
        return {}
    # A workstation can also hold independent checkouts and handoff packages.
    # Only this Supervisor's own checkout consumes Gateway 85 presentation data.
    config = windows_supervisor.read_json(windows_supervisor.CONFIG)
    if not isinstance(config, dict) or not config.get("root"):
        raise SetupError("Windows Supervisor の設定を確認してください。")
    if Path(config["root"]).resolve() != root.resolve():
        return {}
    config = windows_supervisor.load_config()
    info = _run(
        root, env, "Gateway の公開設定を確認", str(windows_supervisor.POWERSHELL),
        "-NoProfile", "-NonInteractive", "-File", "scripts/start_aoitalk_native.ps1",
        "-PublicSettings", "-BackendPort", str(config["backend_port"]),
        "-FrontendPort", str(config["frontend_port"]),
    )
    public = json.loads(info)
    if not isinstance(public, dict) or set(public) != PUBLIC or not all(isinstance(v, str) for v in public.values()):
        raise SetupError("Gateway の公開設定が不正です。")
    return public
    # edition:personal end dev
    return {}


def _configured(root: Path, inherited: Mapping[str, str], env: dict[str, str]) -> dict[str, str]:
    from dotenv import dotenv_values

    path = _physical(root, ".env")
    settings = dotenv_values(path, interpolate=False)
    for key in PUBLIC | PROFILE | {"PLAYWRIGHT_BROWSERS_PATH"}:
        value = inherited.get(key, settings.get(key))
        if value is not None:
            if "${" in value:
                raise SetupError(f"{key} には展開済みの値を設定してください。")
            env[key] = value
    env.update(_supervisor(root, env))
    return {key: value for key, value in env.items() if key in PUBLIC | PROFILE}


_BROWSER_PROBE = """
const { createRequire } = require("node:module");
const { pathToFileURL } = require("node:url");
const path = require("node:path");
const fs = require("node:fs");
const app = createRequire(path.resolve("apps/browser/package.json"));
const { chromium } = app("playwright");
if (!fs.statSync(chromium.executablePath()).isFile()) process.exit(1);
import(pathToFileURL(app.resolve("@jkudish/jev-browser")).href).then(api => {
  if (typeof api.navigate !== "function") process.exitCode = 1;
}).catch(() => { process.exitCode = 1; });
"""


def _install(root: Path, env: dict[str, str], *, source: Path) -> None:
    if source == root:
        _run(root, env, "SolidJS の依存を準備", PNPM, "--dir", "apps/web", "install", "--frozen-lockfile")
        _run(root, env, "Jev の依存を準備", PNPM, "--dir", "apps/browser", "install",
             "--ignore-workspace", "--frozen-lockfile", "--ignore-scripts")
    # edition:personal begin dev
    else:
        from scripts.runtime_snapshot import dependencies

        dependencies(root, source, "browser")
    # edition:personal end dev
    # Keep the executable cache separate from persistent per-user profiles.
    # A configured shared Playwright cache remains authoritative.
    if not env.get("PLAYWRIGHT_BROWSERS_PATH"):
        path = _physical(root, "cache/managed-browser", directory=True, optional=True)
        path.mkdir(parents=True, exist_ok=True)
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(_physical(root, "cache/managed-browser", directory=True))
    # Chromium is explicit. Never run upstream postinstall or enroll an agent skill.
    _run(source, env, "専用 Chromium を準備", "node", "apps/browser/node_modules/playwright/cli.js",
         "install", "chromium", "--no-shell")
    _run(source, env, "Jev と Chromium の読込を確認", "node", "-e", _BROWSER_PROBE)


def prepare(root: Path) -> str:
    """Verify a fresh candidate before migration and select it only after schema success."""
    if root / "venv" != Path(sys.prefix).absolute() or sys.prefix == sys.base_prefix:
        raise SetupError("このリポジトリの venv の Python で実行してください。")
    env = _tools(os.environ)
    preflight(root, env)
    temp = root / "temp"
    temp.mkdir(exist_ok=True)
    with ExitStack() as stack:
        source = root
        # edition:personal begin dev
        if WINDOWS and (root / ".git").exists():
            from scripts import runtime_snapshot

            stack.enter_context(runtime_snapshot.operation(root))
            source = runtime_snapshot.snapshot(root, runtime_snapshot.main_revision(root))
        # edition:personal end dev
        directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="native-setup-", dir=temp))
        scratch = Path(directory)
        env.update(TEMP=directory, TMP=directory, TMPDIR=directory)
        settings = _configured(root, os.environ, env)
        _install(root, env, source=source)
        print("[setup] Rust と SolidJS の候補をビルドします。", flush=True)
        candidate = runtime.build(root=root, source=source, scratch=scratch, environ=settings)
        if WINDOWS:
            print("[setup] Supervisor と launcher をビルドします。", flush=True)
            native_bins.ensure(root, env, source=source)
        with runtime.prepared_activation(candidate.generation, root=root, environ=settings) as selection:
            # Database credentials belong only to the schema tool. It also reads root/.env.
            db_env = {**os.environ, "TEMP": directory, "TMP": directory, "TMPDIR": directory}
            _run(root, db_env, "Alembic のマイグレーションと head 照合", str(_python(root)), "-B",
                 "scripts/init_db_schema.py")
            selected = selection.commit()
    return selected.generation


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "prepare"))
    args = parser.parse_args(argv)
    try:
        if args.action == "preflight":
            preflight(ROOT, _tools(os.environ))
        else:
            print("[setup] 次回起動の世代を選択しました。", prepare(ROOT))
        return 0
    except (SetupError, runtime.BuildError, native_bins.BinaryError) as exc:
        print(f"[setup] {exc}", file=sys.stderr)
    except FileNotFoundError as exc:
        name = Path(exc.filename).name if exc.filename else "ツール"
        print(f"[setup] {name} が見つかりません。PATH とセットアップ要件を確認してください。", file=sys.stderr)
    except (OSError, ValueError, ImportError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"[setup] 環境または入力を確認してください。{type(exc).__name__}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
