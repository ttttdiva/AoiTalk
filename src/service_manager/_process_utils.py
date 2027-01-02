"""プロセス追跡・ポート管理ユーティリティ。

`service_manager` パッケージの子プロセス追跡リストと、ポート占有プロセスの停止・
ポート待機などの低レベルユーティリティを提供する。挙動は分割前の
`service_manager.py` と同一（機械的移設）。

補足: `_terminate_process_tree` / `stop_openai_compatible_local_servers` /
`_resolve_caddy_binary` は、テストが `service_manager._IS_WINDOWS` を monkeypatch
した状態で本体が実行される（=ファサード名前空間の値を参照する必要がある）ため、
本モジュールではなくパッケージ `__init__.py`（ファサード）側に定義している。
"""

import json
import logging
import math
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from src.utils.logging_config import FILE_ONLY_LOG_EXTRA
from src.utils.owned_launch import (
    ProcessIdentity as _OwnedProcessIdentity,
    canonical_path as _canonical_process_path,
    capture_tree,
    identity_matches as _owned_process_identity_matches,
    read_identity as _read_owned_process_identity,
)

_IS_WINDOWS = sys.platform == "win32"

_child_processes: list[subprocess.Popen] = []
_openai_compatible_local_processes: list[subprocess.Popen] = []
_OWNED_LOCAL_RUNTIME_LEDGER_LOCK = threading.RLock()
_OWNED_CREATE_TIME_TOLERANCE = 0.01
logger = logging.getLogger(__name__)


def _owned_local_runtime_ledger_path() -> Path:
    from src.runtime_paths import HOME_ROOT

    return HOME_ROOT / "cache" / "owned_local_runtime_processes.json"


def _normalize_owned_endpoint(endpoint: str | None) -> str:
    value = str(endpoint or "").strip().rstrip("/")
    return value.casefold() if value else ""


def _read_owned_local_runtime_ledger_unlocked() -> list[dict[str, object]]:
    path = _owned_local_runtime_ledger_path()
    try:
        if not path.is_file():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
    except Exception:
        logger.debug("owned local runtime ledger read failed", exc_info=True)
    return []


def _write_owned_local_runtime_ledger_unlocked(records: list[dict[str, object]]) -> None:
    path = _owned_local_runtime_ledger_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(
            json.dumps(records, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except Exception:
        logger.debug("owned local runtime ledger write failed", exc_info=True)


def _record_owned_local_runtime_process(
    proc: object,
    *,
    runtime: str,
    model: str,
    endpoint: str,
) -> bool:
    """Persist AoiTalk ownership of a launched local runtime process."""
    try:
        pid = int(getattr(proc, "pid", None))
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        create_time = float(psutil.Process(pid).create_time())
    except (psutil.Error, OSError, TypeError, ValueError):
        return False
    record = {
        "pid": pid,
        "create_time": create_time,
        "runtime": str(runtime or "").strip(),
        "model": str(model or "").strip(),
        "endpoint": _normalize_owned_endpoint(endpoint),
    }
    if not record["runtime"] or not record["endpoint"]:
        return False
    with _OWNED_LOCAL_RUNTIME_LEDGER_LOCK:
        records = [
            row
            for row in _read_owned_local_runtime_ledger_unlocked()
            if int(row.get("pid") or 0) != pid
        ]
        records.append(record)
        _write_owned_local_runtime_ledger_unlocked(records)
    return True


def _forget_owned_local_runtime_process(
    *,
    pid: int | None = None,
    runtime: str | None = None,
    model: str | None = None,
    endpoint: str | None = None,
) -> int:
    """Remove matching entries from the persistent ownership ledger."""
    norm_endpoint = _normalize_owned_endpoint(endpoint)
    target_runtime = str(runtime or "").strip()
    target_model = str(model or "").strip()
    with _OWNED_LOCAL_RUNTIME_LEDGER_LOCK:
        existing = _read_owned_local_runtime_ledger_unlocked()
        if not existing:
            return 0
        kept: list[dict[str, object]] = []
        removed = 0
        for row in existing:
            matches = True
            if pid is not None and int(row.get("pid") or 0) != int(pid):
                matches = False
            if target_runtime and str(row.get("runtime") or "").strip() != target_runtime:
                matches = False
            if target_model and str(row.get("model") or "").strip() != target_model:
                matches = False
            if norm_endpoint and _normalize_owned_endpoint(str(row.get("endpoint") or "")) != norm_endpoint:
                matches = False
            if matches:
                removed += 1
            else:
                kept.append(row)
        if removed:
            _write_owned_local_runtime_ledger_unlocked(kept)
        return removed


def _owned_record_is_alive(row: dict[str, object]) -> bool:
    try:
        pid = int(row.get("pid") or 0)
        expected_created = float(row.get("create_time"))
    except (TypeError, ValueError):
        return False
    if pid <= 0 or not math.isfinite(expected_created):
        return False
    try:
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return False
        actual_created = float(proc.create_time())
    except (psutil.Error, OSError, TypeError, ValueError):
        return False
    return math.isclose(
        actual_created,
        expected_created,
        rel_tol=0.0,
        abs_tol=_OWNED_CREATE_TIME_TOLERANCE,
    )


def _find_owned_local_runtime_records(
    *,
    runtime: str | None = None,
    model: str | None = None,
    endpoint: str | None = None,
) -> list[dict[str, object]]:
    """Return live persisted records whose PID and create_time still match."""
    norm_endpoint = _normalize_owned_endpoint(endpoint)
    target_runtime = str(runtime or "").strip()
    target_model = str(model or "").strip()
    with _OWNED_LOCAL_RUNTIME_LEDGER_LOCK:
        existing = _read_owned_local_runtime_ledger_unlocked()
        if not existing:
            return []
        alive_rows: list[dict[str, object]] = []
        matched: list[dict[str, object]] = []
        pruned = False
        for row in existing:
            if not _owned_record_is_alive(row):
                pruned = True
                continue
            alive_rows.append(row)
            if target_runtime and str(row.get("runtime") or "").strip() != target_runtime:
                continue
            if target_model and str(row.get("model") or "").strip() != target_model:
                continue
            if norm_endpoint and _normalize_owned_endpoint(str(row.get("endpoint") or "")) != norm_endpoint:
                continue
            matched.append(dict(row))
        if pruned:
            _write_owned_local_runtime_ledger_unlocked(alive_rows)
        return matched


def _stop_persisted_owned_local_runtime_records(
    *,
    runtime: str | None = None,
    model: str | None = None,
    endpoint: str | None = None,
) -> int:
    """Stop live persisted AoiTalk-owned processes by exact PID + create_time."""
    records = _find_owned_local_runtime_records(
        runtime=runtime,
        model=model,
        endpoint=endpoint,
    )
    stopped = 0
    for row in records:
        pid = int(row.get("pid") or 0)
        if not _owned_record_is_alive(row):
            _forget_owned_local_runtime_process(pid=pid)
            continue
        try:
            parent = psutil.Process(pid)
            children = parent.children(recursive=True)
            targets = list(reversed(children)) + [parent]
            for proc in targets:
                try:
                    proc.terminate()
                except psutil.Error:
                    pass
            _, alive = psutil.wait_procs(targets, timeout=5.0)
            for proc in alive:
                try:
                    proc.kill()
                except psutil.Error:
                    pass
            if alive:
                psutil.wait_procs(alive, timeout=2.0)
            stopped += 1
        except psutil.NoSuchProcess:
            pass
        except Exception:
            logger.warning("Failed to stop persisted local runtime PID %s", pid, exc_info=True)
            continue
        _forget_owned_local_runtime_process(pid=pid)
    return stopped

SUPERVISED_STARTUP_ENV = "AOITALK_SUPERVISED_STARTUP"


def _capture_owned_process_tree(proc: subprocess.Popen) -> tuple[_OwnedProcessIdentity, ...] | None:
    """Capture the launcher and every current descendant with stable identity."""
    try:
        return capture_tree(int(proc.pid), strict=True)
    except (TypeError, ValueError):
        return None


def _supervised_startup_enabled() -> bool:
    """Whether startup is owned by a supervisor that must fail closed.

    Manual/local launch keeps the historical port cleanup behavior.  The
    supervised launcher cannot know whether an occupied listener is an older
    managed process or an operator's process, so it must never terminate one.
    """
    return os.environ.get(SUPERVISED_STARTUP_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _track_child_process(
    proc: subprocess.Popen,
    *,
    openai_compatible_local: bool = False,
) -> None:
    _child_processes.append(proc)
    if openai_compatible_local:
        _openai_compatible_local_processes.append(proc)


def _remove_tracked_process(proc: subprocess.Popen) -> None:
    try:
        _child_processes.remove(proc)
    except ValueError:
        pass
    try:
        _openai_compatible_local_processes.remove(proc)
    except ValueError:
        pass
    if getattr(proc, "_aoi_local_runtime", None):
        try:
            pid = int(getattr(proc, "pid", None))
        except (TypeError, ValueError):
            pid = 0
        if pid > 0:
            _forget_owned_local_runtime_process(pid=pid)


def _extract_port_from_netstat_address(address: str) -> int | None:
    """Extract the local port from a Windows netstat address column."""
    if not address:
        return None

    if address.startswith("["):
        _, sep, port_text = address.rpartition("]:")
    else:
        _, sep, port_text = address.rpartition(":")

    if not sep or not port_text.isdigit():
        return None
    return int(port_text)


def _listening_pid_for_netstat_line(line: str, port: int) -> str | None:
    """Return the PID when a Windows netstat TCP LISTENING line matches port."""
    parts = line.split()
    if len(parts) < 5 or parts[0].upper() != "TCP":
        return None

    local_address = parts[1]
    state = parts[3].upper()
    pid = parts[4]
    if state != "LISTENING":
        return None
    if _extract_port_from_netstat_address(local_address) != port:
        return None
    return pid if pid.isdigit() and int(pid) > 0 else None


def _fail_closed_for_supervised_startup(port: int) -> None:
    """Refuse an occupied port without ever terminating its listener."""
    # A listener that accepts localhost connections is enough evidence to
    # reject startup.  If the race changes between this check and bind(), the
    # bind itself still fails; neither path invokes a process termination API.
    if _is_port_open("127.0.0.1", port, timeout_seconds=0.25):
        raise RuntimeError(
            f"ポート {port} は既に使用中のため、supervised startupを中止しました"
        )


def _kill_existing_on_port(port: int) -> None:
    """Stop existing listener on the given port before starting services."""
    if _supervised_startup_enabled():
        _fail_closed_for_supervised_startup(port)
        return
    if _IS_WINDOWS:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(
                f"ポート {port} の使用状況を確認できませんでした"
                + (f": {detail}" if detail else "")
            )

        pids = {
            pid
            for line in result.stdout.splitlines()
            if (pid := _listening_pid_for_netstat_line(line, port))
        }
        kill_errors: list[str] = []
        for pid in sorted(pids, key=int):
            kill_result = subprocess.run(
                ["taskkill", "/PID", pid, "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if kill_result.returncode != 0:
                detail = (kill_result.stderr or kill_result.stdout or "").strip()
                kill_errors.append(f"PID {pid}: {detail or 'taskkill failed'}")

        if kill_errors:
            recheck = subprocess.run(
                ["netstat", "-ano"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if recheck.returncode != 0:
                detail = (recheck.stderr or recheck.stdout or "").strip()
                raise RuntimeError(
                    f"ポート {port} の停止結果を確認できませんでした"
                    + (f": {detail}" if detail else "")
                )
            remaining_pids = {
                pid
                for line in recheck.stdout.splitlines()
                if (pid := _listening_pid_for_netstat_line(line, port))
            }
            failed_pids = {
                error.split(":", 1)[0].removeprefix("PID ")
                for error in kill_errors
            }
            if failed_pids & remaining_pids:
                raise RuntimeError(
                    f"ポート {port} を解放できませんでした"
                    f" ({'; '.join(kill_errors)})"
                )

        if not _wait_for_port_closed(
            "127.0.0.1",
            port,
            timeout_seconds=5,
        ):
            detail = "; ".join(kill_errors)
            raise RuntimeError(
                f"ポート {port} を解放できませんでした"
                + (f" ({detail})" if detail else "")
            )

        for pid in sorted(pids, key=int):
            logger.info(
                "Stopped existing process on port %s (PID %s)",
                port,
                pid,
                extra=FILE_ONLY_LOG_EXTRA,
            )
        return

    kill_errors: list[str] = []
    try:
        result = subprocess.run(
            ["lsof", "-ti", f":{port}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        pids = [p.strip() for p in result.stdout.splitlines() if p.strip().isdigit()]
        for pid in pids:
            try:
                kill_result = subprocess.run(
                    ["kill", "-9", pid],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if kill_result.returncode != 0:
                    detail = (kill_result.stderr or kill_result.stdout or "").strip()
                    kill_errors.append(f"PID {pid}: {detail or 'kill failed'}")
            except Exception as exc:
                kill_errors.append(f"PID {pid}: {exc}")
    except FileNotFoundError:
        pass
    except Exception as exc:
        kill_errors.append(f"lsof: {exc}")

    try:
        fuser_result = subprocess.run(
            ["fuser", "-k", f"{port}/tcp"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if fuser_result.returncode not in (0, 1):
            detail = (fuser_result.stderr or fuser_result.stdout or "").strip()
            kill_errors.append(f"fuser: {detail or 'fuser failed'}")
    except FileNotFoundError:
        pass
    except Exception as exc:
        kill_errors.append(f"fuser: {exc}")

    if not _wait_for_port_closed("127.0.0.1", port, timeout_seconds=5):
        detail = "; ".join(kill_errors)
        raise RuntimeError(
            f"ポート {port} を解放できませんでした"
            + (f" ({detail})" if detail else "")
        )


def _read_log_tail(path: Path, max_chars: int = 3000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return "(log file not found)"
    except Exception as exc:
        return f"(failed to read log: {exc})"
    return text[-max_chars:]


def _web_log_dir(project_root: Path) -> Path:
    """HTTP 境界ログ（frontend / Caddy）用ディレクトリ。"""
    log_dir = project_root / "logs/web"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def _models_log_dir(project_root: Path) -> Path:
    """ローカル LLM サーバーログ用ディレクトリ。"""
    log_dir = project_root / "logs/models"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def _service_log_dir(project_root: Path) -> Path:
    """後方互換: 旧 logs/services は web へ誘導する。"""
    return _web_log_dir(project_root)


def _is_port_open(host: str, port: int, timeout_seconds: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return True
    except OSError:
        return False


def _wait_for_port(host: str, port: int, timeout_seconds: float) -> bool:
    deadline = time.monotonic() + timeout_seconds
    if timeout_seconds <= 0:
        return False
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            with socket.create_connection(
                (host, port),
                timeout=min(1.0, remaining),
            ):
                return True
        except OSError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.25, remaining))


def _wait_for_port_closed(host: str, port: int, timeout_seconds: float) -> bool:
    """Wait until no listener accepts connections on the target port."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not _is_port_open(host, port, timeout_seconds=0.25):
            return True
        time.sleep(0.1)
    return not _is_port_open(host, port, timeout_seconds=0.25)


def _wait_for_process_port(
    proc: subprocess.Popen,
    host: str,
    port: int,
    timeout_seconds: float,
    *,
    cancel_event=None,
) -> bool:
    """Wait for a stable listener while ensuring its launcher stays alive."""
    deadline = time.monotonic() + timeout_seconds
    def checkpoint():
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Managed local model startup was cancelled")

    while time.monotonic() < deadline:
        checkpoint()
        if proc.poll() is not None:
            return False
        if _is_port_open(host, port, timeout_seconds=0.25):
            checkpoint()
            stable_until = min(deadline, time.monotonic() + 1.0)
            while time.monotonic() < stable_until:
                checkpoint()
                if proc.poll() is not None:
                    return False
                if not _is_port_open(host, port, timeout_seconds=0.25):
                    break
                checkpoint()
                time.sleep(0.1)
            else:
                return True
        time.sleep(0.1)
    return False
