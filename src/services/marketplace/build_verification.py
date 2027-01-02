"""カードの成果を workspace で実際に build / test し、証拠を作る共通の実行器。

独立 QA(``executors.qa_evidence``)と、成果物を引き渡すアプリの固定工程が同じ形式で使う。
実行する命令はプロジェクトの中身から決め、LLM の申告は使わない。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, Callable, Mapping

from . import change_scope

_COMMAND_TIMEOUT_SECONDS = 900
_OUTPUT_TAIL_CHARS = 2000
_SECRET_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "AUTH", "COOKIE")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _walk_files(root: Path):
    for current, directories, files in os.walk(root):
        directories[:] = sorted(d for d in directories if d not in change_scope.EXCLUDED_DIRS)
        for name in sorted(files):
            yield Path(current) / name


def workspace_digest(root: Path, *, new_job_outputs: Mapping[str, str] | None = None) -> str:
    """生成物・依存物を除いたソースの内容ハッシュ。検証後の変更を検出する。"""

    digest = hashlib.sha256()
    root = Path(root)
    for path in _walk_files(root):
        if path.suffix in {".pyc", ".log"}:
            continue
        relative = path.relative_to(root).as_posix()
        try:
            content = hashlib.sha256(path.read_bytes()).digest()
        except OSError:
            content = b"<unreadable>"
        if new_job_outputs and new_job_outputs.get(relative) == content.hex():
            continue
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(content)
    return digest.hexdigest()


def detect_verification_commands(root: Path) -> tuple[list[dict[str, Any]], list[str], str | None]:
    """プロジェクト種別から実行する build/test を決める（LLM の申告は使わない）。"""

    root = Path(root)
    commands: list[dict[str, Any]] = []
    kinds: list[str] = []
    # A large frontend tree can precede tests/ in traversal order. A fixed
    # prefix silently loses Python test discovery. Stream the tree and retain
    # only relevant names; do not make discovery depend on traversal order.
    names = {path.relative_to(root).as_posix() for path in _walk_files(root)
             if path.parent == root or path.suffix.lower() in {".py", ".php"}}

    def add(name: str, argv: list[str]) -> None:
        commands.append({"name": name, "argv": argv})

    if "package.json" in names:
        kinds.append("node")
        try:
            package = json.loads((root / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [], kinds, "package_json_invalid"
        locks = [name for name, lock in (("npm", "package-lock.json"), ("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock")) if lock in names]
        declared = str(package.get("packageManager") or "").split("@", 1)[0]
        if declared in {"npm", "pnpm", "yarn"}:
            manager = declared
        elif len(locks) > 1:
            return [], kinds, "package_manager_ambiguous"
        else:
            manager = locks[0] if locks else "npm"
        if package.get("dependencies") or package.get("devDependencies"):
            if manager == "npm":
                add("install", ["npm", "ci"] if "package-lock.json" in names else ["npm", "install", "--no-audit", "--no-fund"])
            else:
                add("install", [manager, "install", "--frozen-lockfile"])
        scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
        for script in ("build", "lint", "typecheck", "test"):
            if isinstance(scripts.get(script), str) and scripts[script].strip():
                add(script, [manager, "run", script])
    # Standalone regression drivers are common in Python-backed static WebUI
    # projects without a package manifest. Their documented entry point may
    # prepare fixtures required by the JavaScript tests; invoking those tests
    # individually (or compiling Python alone) is not equivalent.
    if "package.json" not in names and "tests/run_regression.py" in names:
        readme = root / "tests" / "README.md"
        try:
            documented = "python tests/run_regression.py" in readme.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            documented = False
        if documented:
            add("regression", [sys.executable, "tests/run_regression.py"])
    python_files = [name for name in names if name.endswith(".py")]
    if python_files or {"pyproject.toml", "setup.py", "requirements.txt"} & names:
        kinds.append("python")
        add("compileall", [sys.executable, "-m", "compileall", "-q", "."])
        if any(Path(name).name.startswith("test_") or Path(name).name.endswith("_test.py") for name in python_files):
            add("pytest", [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    if "go.mod" in names:
        kinds.append("go")
        add("go build", ["go", "build", "./..."])
        add("go test", ["go", "test", "./..."])
    if "Cargo.toml" in names:
        kinds.append("rust")
        add("cargo check", ["cargo", "check"])
        add("cargo test", ["cargo", "test"])
    php_files = sorted(name for name in names if name.endswith(".php"))[:50]
    if php_files:
        kinds.append("php")
        for name in php_files:
            add(f"php -l {name}", ["php", "-l", name])
    if not commands:
        return [], kinds, "no_verification_commands"
    return commands, kinds, None


def verification_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not any(marker in key.upper() for marker in _SECRET_ENV_MARKERS)}
    env["CI"] = "1"
    return env


class VerificationCancelled(RuntimeError):
    """The owner cancelled an independent verification before it finished."""


def _run_cancellable(argv, root, env, timeout, stop, *, idle_progress=False, progress_path=None, hard_deadline=None):
    from src.tools.os_operations.command_executor import terminate_process_tree

    if stop.is_set():
        raise VerificationCancelled()
    deadline = time.monotonic() + timeout

    def progress_size():
        if progress_path:
            try:
                return Path(progress_path).stat().st_size
            except OSError:
                pass
        return 0

    # communicate(timeout=...) exposes partial output on POSIX, but on Windows
    # it buffers each pipe in a reader thread until EOF. A continuously running
    # command can therefore appear idle for the entire timeout on Windows.
    # Read both streams incrementally on every platform and retain the exact
    # bytes for the existing evidence digest.
    buffers = (bytearray(), bytearray())
    lock = Lock()
    readers_done = (Event(), Event())
    read_errors = []

    def read_stream(stream, buffer, done):
        try:
            while True:
                data = stream.read1(65536)
                if not data:
                    break
                with lock:
                    buffer.extend(data)
        except (OSError, ValueError) as exc:
            with lock:
                read_errors.append(exc)
        finally:
            done.set()

    def captured():
        with lock:
            return tuple(bytes(buffer) for buffer in buffers)

    def progress():
        with lock:
            sizes = tuple(len(buffer) for buffer in buffers)
        return (*sizes, progress_size())

    observed = progress()
    with subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=os.name != "nt", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        readers = [
            Thread(target=read_stream, args=(stream, buffer, done), daemon=True)
            for stream, buffer, done in zip((process.stdout, process.stderr), buffers, readers_done)
        ]
        for reader in readers:
            reader.start()
        try:
            while not stop.is_set():
                now = time.monotonic()
                if hard_deadline is not None and now >= hard_deadline:
                    raise subprocess.TimeoutExpired(argv, timeout)
                if idle_progress:
                    current = progress()
                    if current != observed:
                        observed = current
                        deadline = now + timeout
                if process.poll() is not None and all(done.is_set() for done in readers_done):
                    if read_errors:
                        raise read_errors[0]
                    stdout, stderr = captured()
                    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
                remaining = min(deadline, hard_deadline if hard_deadline is not None else float("inf")) - now
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                stop.wait(min(0.1, remaining))
            raise VerificationCancelled()
        except BaseException as exc:
            terminate_process_tree(process, grace_seconds=0.5)
            process.wait()
            for reader in readers:
                reader.join()
            if isinstance(exc, subprocess.TimeoutExpired):
                exc.stdout, exc.stderr = captured()
            raise


def run_build_verification(root: Path, *, timeout: float = _COMMAND_TIMEOUT_SECONDS,
                           commands: list[dict[str, Any]] | None = None,
                           env_overrides: dict[str, str] | None = None,
                           on_command: Callable | None = None, stop: Event | None = None,
                           continue_after_failure: Callable[[int, dict[str, Any]], bool] | None = None,
                           idle_progress: bool = False,
                           hard_deadline: float | None = None) -> dict[str, Any]:
    """workspace で build/test を実際に実行し、証拠を返す。"""

    root = Path(root).resolve()
    started = _now()
    reason = None
    kinds: list[str] = []
    if commands is None:
        commands, kinds, reason = detect_verification_commands(root)
    results = []
    env = verification_env()
    env.update(env_overrides or {})
    for index, command in enumerate(commands):
        if stop is not None and stop.is_set():
            raise VerificationCancelled()
        if on_command:
            on_command(index + 1, len(commands), command, None)
        argv = list(command["argv"])
        executable = shutil.which(argv[0]) or argv[0]
        begin = time.monotonic()
        timed_out = False
        try:
            if stop is None:
                completed = subprocess.run([executable, *argv[1:]], cwd=str(root), capture_output=True, timeout=timeout,
                                           env=env, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                completed = _run_cancellable([executable, *argv[1:]], root, env, timeout, stop,
                                             idle_progress=idle_progress, progress_path=command.get("progress_path"),
                                             hard_deadline=hard_deadline)
            output = (completed.stdout or b"") + (b"\n" if completed.stdout and completed.stderr else b"") + (completed.stderr or b"")
            exit_code: int | None = completed.returncode
        except VerificationCancelled:
            if on_command:
                on_command(index + 1, len(commands), command, {"cancelled": True, "duration_seconds": time.monotonic() - begin})
            raise
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            output = (exc.stdout or b"") + (exc.stderr or b"")
            exit_code = None
        except OSError as exc:
            output = f"command could not start: {type(exc).__name__}".encode()
            exit_code = None
        text = output.decode("utf-8", "replace")
        results.append({
            "name": command["name"], "argv": argv, "exit_code": exit_code, "timed_out": timed_out,
            "duration_seconds": round(time.monotonic() - begin, 3),
            "output_bytes": len(output), "output_sha256": hashlib.sha256(output).hexdigest(),
            "output_tail": text[-_OUTPUT_TAIL_CHARS:],
        })
        if on_command:
            on_command(index + 1, len(commands), command, results[-1])
        if exit_code != 0:
            reason = reason or "command_failed"
            if not continue_after_failure or not continue_after_failure(len(results) - 1, results[-1]):
                break
    passed = bool(results) and all(item["exit_code"] == 0 for item in results) and len(results) == len(commands)
    return {
        "version": 1, "project_types": kinds, "started_at": started, "finished_at": _now(),
        "commands": results, "planned_commands": [command["name"] for command in commands],
        "passed": passed, "reason": None if passed else (reason or "not_run"),
        "workspace_digest": workspace_digest(root),
    }


def evidence_summary(evidence: Mapping[str, Any]) -> str:
    exceptions = evidence.get("baseline_exceptions")
    verdict = "差分検証合格（既存失敗あり）" if exceptions else "PASS" if evidence.get("passed") else "FAIL"
    lines = ["## 独立 build/test 証拠（QA Step が workspace で実行）",
             f"- 判定: {verdict}" + (f"（{evidence.get('reason')}）" if evidence.get("reason") else "")]
    for item in evidence.get("commands") or []:
        lines.append(f"- `{' '.join(item.get('argv') or [])}` → exit {item.get('exit_code')}"
                     + ("（timeout）" if item.get("timed_out") else "")
                     + f"、出力 sha256 {str(item.get('output_sha256'))[:16]}…")
    if profiles := evidence.get("verification_profiles"):
        lines.append(f"- 補完検証: 統合先 {profiles['target_commit']} の設定で初回skipを再試行。"
                     f"実行合格 {len(profiles['passed_nodes'])}、指定プロファイルで未検証 {len(profiles['unverified_nodes'])}。")
        for name in profiles["unverified_files"] + profiles["unverified_nodes"] + profiles["other_skipped_nodes"]:
            lines.append(f"- 未検証の試験: {name}")
    if exceptions:
        lines.append(f"- 基準コミット {exceptions['base_commit']} で同一の失敗を再現した件数: "
                     f"{exceptions['baseline_confirmed_count']}。対象: " + "、".join(exceptions["failure_paths"]))
    if not evidence.get("commands"):
        lines.append("- 実行できる build/test がありませんでした（未実施。PASS ではありません）")
    lines.append(f"- 検証時ワークスペースハッシュ: {evidence.get('workspace_digest')}")
    scope = evidence.get("change_scope")
    if isinstance(scope, Mapping):
        changed = scope.get("changed_paths") or []
        lines.append("- 変更範囲（制作開始前の基準との差）: " + ("、".join(changed[:20]) if changed else "なし")
                     if scope.get("available") else "- 変更範囲: 基準が無く実測できていません（未検証）")
    return "\n".join(lines)
