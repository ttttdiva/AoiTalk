"""ビルドと再起動を分離し、あらゆる作業に優先して即時に再起動する。"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

if __name__ == "__main__":
    import runtime_snapshot

    try:
        sys.exit(runtime_snapshot.run(
            __file__,
            selected=any(arg in sys.argv for arg in ("--start-only", "--verify-after", "--handoff")),
            lock=False,
        ))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"起動ソースを用意できません。{error}")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.runtime_paths import HOME_ROOT as AOI, SOURCE_ROOT, home_for  # noqa: E402


GW = Path(os.environ.get("AOITALK_GATEWAY_ROOT") or AOI.parent / "85_CaddyGateway")
HEALTH_URL = "http://127.0.0.1:3000/api/health"
LOGIN_URL = "http://127.0.0.1:3002/at/login"
SUPERVISOR_URL = "http://127.0.0.1:6044/at/.gateway/mobile/runtime"
SUPERVISOR_HEADERS = {"Host": "127.0.0.1:6044"}
SUPERVISOR_HEALTH_URL = "http://127.0.0.1:6199/__supervisor/healthz"
LAUNCHER_SCRIPT = "Start-AoiTalk-Supervised.ps1"
LAUNCHER_EXIT_WAIT_SECONDS = 120.0
LAUNCHER_FORCE_WAIT_SECONDS = 5.0
START_ATTEMPTS = 3
NEW_BOOT_WAIT_SECONDS = 30.0
START_STALL_SECONDS = 300.0
START_CEILING_SECONDS = 1500.0
BOOT_POLL_SECONDS = 2.0
NEXT_PORT = 3002
SLOW_START_CODES = {"startup_timeout", "service_not_ready"}
RETRYABLE_START_CODES = {"startup_failed", "port_conflict"}
MAIN_EXIT_WAIT_SECONDS = 60.0
FORCE_EXIT_GRACE_SECONDS = 15.0
FORCE_PORT_WAIT_SECONDS = 20.0
EXIT_START_BLOCKED = 4
START_ONLY_COMMAND = r"venv\Scripts\python.exe scripts\restart_aoitalk.py --start-only"
SUPERVISOR_TASK = "85_CaddyGateway - Supervisor"
GATE_TIMEOUT_SECONDS = 1.0
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

sys.path.insert(0, str(SOURCE_ROOT / "plugins" / "AoiTalk_Plugin"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


from scripts import build_native_runtime as native, native_bins, runtime_snapshot, start_native, windows_supervisor  # noqa: E402


_web_headers: dict[str, str] | None = None
_stopped_at_wall: float | None = None


async def operator_session(fn):
    """Use the authenticated Web request or the existing CLI operator login."""
    if _web_headers is None:
        from aoitalk_plugin import aoitalk_manage

        return await aoitalk_manage._session(fn)
    from types import SimpleNamespace
    import httpx

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:3000", headers=_web_headers,
        trust_env=False, follow_redirects=False, timeout=10.0,
    ) as client:
        return await fn(SimpleNamespace(http=client))


def read_web_request() -> str:
    global _web_headers
    from src.services.managed_admin_restart import AUTH_HEADERS

    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError
        request = json.loads(raw)
        boot_id = str(uuid.UUID(request["boot_id"]))
        headers = request["headers"]
        if not isinstance(headers, dict) or not headers or any(
            key not in AUTH_HEADERS or not isinstance(value, str)
            or "\r" in value or "\n" in value
            for key, value in headers.items()
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError, OSError):
        raise Abort("pre", "Web再起動要求を読み取れません") from None
    _web_headers = headers
    return boot_id


class Abort(Exception):
    def __init__(self, stage: str, reason: str, code: int = 2, **detail):
        super().__init__(reason)
        self.stage, self.reason, self.code, self.detail = stage, reason, code, detail


def emit(stage: str, **fields) -> None:
    print(json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(), "stage": stage, **fields}, ensure_ascii=False), flush=True)


def invoking_process() -> tuple[int, str | None]:
    """PID and name of the caller, looking past the Windows venv redirector."""
    pid = os.getppid()
    try:
        import psutil

        process = psutil.Process()
        parent = process.parent()
        if (parent is not None and sys.prefix != sys.base_prefix
                and os.path.normcase(parent.exe()) == os.path.normcase(sys.executable)):
            pid, parent = parent.ppid(), parent.parent()
        return pid, parent.name() if parent is not None else None
    except Exception:  # noqa: BLE001 - the caller may be gone or protected
        return pid, None


def record_execution(mode: str) -> None:
    """Append who ran this operator. Never record arguments, environment or user data.

    A restart is also the recovery path, so a failed write is reported and ignored.
    """
    try:
        parent_pid, parent_name = invoking_process()
        line = json.dumps({
            "execution_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "mode": mode,
            "parent_pid": parent_pid,
            "parent_name": parent_name,
            "cwd": os.getcwd(),
        }) + "\n"
        log = AOI / "logs" / "maintenance" / "restart-audit.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab", buffering=0) as out:
            out.write(line.encode("ascii"))
    except Exception as exc:  # noqa: BLE001 - never block a restart or recovery
        emit("audit", ok=False, error=type(exc).__name__)


def lower_priority() -> None:
    """Lower the current build process priority so it never starves running work."""
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)
        except Exception:  # noqa: BLE001 - best effort
            pass
    else:
        try:
            os.nice(10)
        except Exception:  # noqa: BLE001 - best effort
            pass


@contextlib.contextmanager
def startup_gate():
    """Try the 58/85 launch gate briefly; never block or refuse a restart if unavailable."""
    if os.name != "nt":
        emit("gate", action="skipped", reason="not_windows")
        yield None
        return
    started = time.monotonic()
    with contextlib.ExitStack() as locks:
        acquired_flag = False
        try:
            locks.enter_context(start_native.backup_start_gate(GW, timeout=GATE_TIMEOUT_SECONDS, clock=time))
            acquired_flag = True
        except TimeoutError:
            emit("gate", action="skipped", reason="timeout",
                 wait_seconds=round(time.monotonic() - started, 3))
        except Exception as exc:  # noqa: BLE001 - restart never stops on gate errors
            emit("gate", action="skipped", reason="error", error=type(exc).__name__,
                 wait_seconds=round(time.monotonic() - started, 3))
        if not acquired_flag:
            yield None
            return
        acquired = datetime.now(timezone.utc).isoformat()
        waited = round(time.monotonic() - started, 3)
        state = {"stopped_at": None}
        try:
            emit("gate", action="acquired", acquired_at=acquired, wait_seconds=waited)
            yield state
        finally:
            locks.close()
            elapsed = (time.monotonic() - state["stopped_at"] if state["stopped_at"] is not None else None)
            emit("gate", action="released", acquired_at=acquired,
                 released_at=datetime.now(timezone.utc).isoformat(), wait_seconds=waited,
                 stopped_to_release_seconds=round(elapsed, 3) if elapsed is not None else None)


def http_json(url: str, *, method: str = "GET", headers=None, timeout: float = 10):
    """Return ``(status, body)``; ``(None, None)`` when nothing answered."""
    request = urllib.request.Request(
        url, method=method, headers=headers or {}, data=b"" if method == "POST" else None
    )
    try:
        with windows_supervisor.OPEN.open(request, timeout=timeout) as response:
            raw, status = response.read(), response.status
            if url == LOGIN_URL and not raw.strip():
                return None, None
    except urllib.error.HTTPError as exc:
        raw, status = exc.read(), exc.code
    except Exception:  # noqa: BLE001 - refused / timeout
        return None, None
    try:
        return status, json.loads(raw.decode("utf-8") or "null")
    except ValueError:
        return status, None


def listening(port: int) -> bool:
    import socket

    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def health() -> dict | None:
    status, body = http_json(HEALTH_URL, timeout=5)
    return body if status == 200 and isinstance(body, dict) and body.get("status") == "ok" else None


def main_revision_safe() -> str | None:
    try:
        return runtime_snapshot.main_revision(AOI)
    except Exception:  # noqa: BLE001
        return None


def native_environment() -> dict[str, str]:
    """Use only the public settings that the supervised launcher resolves."""
    if GW != AOI.parent / "85_CaddyGateway":
        raise Abort("build", "起動と再起動の Gateway が異なります")
    source = SOURCE_ROOT
    script = source / "scripts" / "start_aoitalk_native.ps1"
    try:
        result = subprocess.run(
            windows_supervisor.ps(script, "-PublicSettings"), cwd=AOI,
            env={key: value for key, value in os.environ.items() if key.upper() in {
                "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT",
                "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMDATA",
                "TEMP", "TMP", "TMPDIR",
            }},
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
            creationflags=windows_supervisor.HIDDEN,
        )
        if result.returncode:
            raise ValueError("branding")
        fields = json.loads(result.stdout.decode("utf-8-sig"))
        allowed = {"AOITALK_PUBLIC_BASE_PATH", "NEXT_PUBLIC_BASE_PATH", "AOITALK_NEXT_PORT", "NEXT_PORT"}
        for name in native.WEB_ENV:
            allowed.update(("AOITALK_" + name, "NEXT_PUBLIC_" + name))
        if (not isinstance(fields, dict) or fields.keys() != allowed
                or any(not isinstance(value, str) for value in fields.values())):
            raise ValueError("public settings")
        return start_native.launch_environment(AOI, {**os.environ, **fields}, 3000, NEXT_PORT)
    except Exception as error:
        raise Abort("build", "公開パス・ポート・ブランド設定を確認できません",
                    error=type(error).__name__) from error


def build_copy(source: Path, env: dict, reuse=None):
    digest, built = native_bins.ensure(AOI, source=source)
    emit("build", binaries="built" if built else "verified", source=digest)
    runtime_snapshot.dependencies(AOI, source, "browser")
    candidate = native.build(root=AOI, source=source, environ=env, reuse=reuse)
    if candidate.metadata["revision"] != source.name:
        raise native.BuildError("起動するコミットと実行世代が一致しません。")
    return candidate


def _list_valid_generations(env: dict) -> list[tuple[float, str, native.NativeRuntime]]:
    """List valid built generations sorted newest-first by manifest mtime."""
    store = native._store(AOI)
    candidates: list[tuple[float, str, native.NativeRuntime]] = []
    seen: set[str] = set()
    pointer = native._pointer(AOI)
    order: list[str] = []
    for key in ("current", "previous"):
        name = pointer.get(key)
        if isinstance(name, str) and name:
            order.append(name)
    if store.is_dir():
        for entry in store.iterdir():
            if entry.is_dir() and re.fullmatch("[0-9a-f]{64}", entry.name):
                order.append(entry.name)
    for name in order:
        if name in seen:
            continue
        seen.add(name)
        try:
            rt = native.resolve_runtime(root=AOI, generation=name, environ=env)
            manifest = store / name / "manifest.json"
            mtime = manifest.stat().st_mtime if manifest.exists() else 0.0
            candidates.append((mtime, name, rt))
        except Exception:  # noqa: BLE001 - skip broken/incompatible generations
            continue
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates


def select_existing_generation(env: dict, *, target_revision: str | None = None) -> tuple[str, str | None, str | None]:
    """Pick the built generation for an immediate restart without building.

    Returns ``(candidate_generation, fallback_generation, candidate_revision)``.
    Refuses ONLY when zero runnable built generations exist.
    """
    valid = _list_valid_generations(env)
    if not valid:
        raise Abort("pre", "起動できるビルド済み世代が1つもありません", code=2)
    pointer = native._pointer(AOI)
    chosen = None
    if target_revision:
        for _mtime, _name, rt in valid:
            if rt.metadata.get("revision") == target_revision:
                chosen = rt
                break
    if chosen is None:
        chosen = valid[0][2]
    fallback = None
    for candidate_name in (pointer.get("current"), pointer.get("previous")):
        if candidate_name and candidate_name != chosen.generation:
            if any(name == candidate_name for _m, name, _rt in valid):
                fallback = candidate_name
                break
    if fallback is None:
        for _m, name, _rt in valid:
            if name != chosen.generation:
                fallback = name
                break
    return chosen.generation, fallback, chosen.metadata.get("revision")


def previous_runtime(env: dict):
    pointer = native._pointer(AOI)
    if not pointer["current"]:
        return None
    try:
        source = runtime_snapshot.selected_source(AOI)
    except FileNotFoundError:
        first = runtime_snapshot._git(
            SOURCE_ROOT, "log", "-1", "--format=%H", "--diff-filter=A",
            "HEAD", "--", "scripts/runtime_snapshot.py",
        )
        source = runtime_snapshot.snapshot(AOI, first)
        emit("build", initial_recovery=first)
        return build_copy(source, env)
    try:
        previous = native.resolve_runtime(root=AOI, environ=env)
    except native.BuildError:
        return build_copy(source, env)
    native_bins.ensure(AOI, source=source)
    return previous


def run_update_build() -> tuple[str, str | None, str] | None:
    """Build main latest at low priority under build.lock.

    Returns ``(candidate_gen, fallback_gen, revision)``, or ``None`` if another
    update build is already running (it will pick up the newest main).
    If main advances during the build, skips intermediate commits and builds
    only the latest.
    """
    lower_priority()
    try:
        lock_ctx = runtime_snapshot.build_lock(AOI, blocking=False)
        with lock_ctx:
            env = native_environment()
            fallback = previous_runtime(env)
            target_rev = runtime_snapshot.main_revision(AOI)
            while True:
                started = time.monotonic()
                emit("build", action="start", revision=target_rev)
                source = runtime_snapshot.snapshot(AOI, target_rev)
                candidate = build_copy(source, env, fallback)
                latest_rev = runtime_snapshot.main_revision(AOI)
                emit("build", ok=True, generation=candidate.generation, revision=target_rev,
                     seconds=round(time.monotonic() - started),
                     superseded=(latest_rev != target_rev))
                if latest_rev != target_rev:
                    target_rev = latest_rev
                    continue
                fallback_gen = fallback.generation if fallback else None
                if fallback_gen == candidate.generation:
                    pointer = native._pointer(AOI)
                    prior = pointer.get("previous")
                    fallback_gen = prior if prior and prior != candidate.generation else None
                return candidate.generation, fallback_gen, target_rev
    except BlockingIOError:
        emit("build", action="skipped", reason="build_already_running")
        return None
    except Abort:
        raise
    except Exception as error:
        raise Abort("build", "実行世代を用意できないため、稼働状態を変更しません",
                    error=type(error).__name__,
                    detail=str(error) if isinstance(error, (native.BuildError, native_bins.BinaryError)) else None) from error


def spawn_update_detached(revision: str | None = None) -> None:
    """Start ``restart_aoitalk.py --update`` detached at low priority after boot."""
    log = AOI / "logs" / "maintenance" / "auto-update.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if os.name == "nt":
        flags |= (
            getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | BELOW_NORMAL_PRIORITY_CLASS
        )
    script = AOI / "scripts" / "restart_aoitalk.py"
    with log.open("ab") as out:
        subprocess.Popen(
            [sys.executable, "-B", "-u", str(script), "--update"],
            cwd=AOI, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
            close_fds=True, creationflags=flags,
        )
    emit("update", action="spawned", target_revision=revision, log=str(log))


@contextlib.contextmanager
def prepared_generation(generation: str):
    """Pin selection across stop and swap. Never keep a lock during boot."""
    env = native_environment()
    with contextlib.ExitStack() as locks:
        try:
            selection = locks.enter_context(native.prepared_activation(
                generation, root=AOI, environ=env,
            ))
            if selection.generation != generation:
                raise Abort("build", "事前確認後に起動世代が変更されました")
        except Abort:
            raise
        except Exception as exc:
            raise Abort("build", "停止前の実行世代を確認できません",
                        error=type(exc).__name__) from exc
        yield selection


def select_generation(selection: native.PreparedActivation, previous: str | None = None) -> None:
    try:
        native.resolve_runtime(root=AOI, generation=selection.generation, environ=native_environment())
        selected = selection.commit(previous=previous)
    except Exception as exc:
        raise Abort(
            "swap", "停止後の世代照合または選択に失敗しました", code=3,
            error=type(exc).__name__, generation=selection.generation,
            recovery=f"対応するソース・公開設定と選択世代を再確認後、{START_ONLY_COMMAND} で復旧してください",
        ) from exc
    emit("swap", ok=True, generation=selected.generation)


def main_entry() -> Path:
    try:
        return runtime_snapshot.selected_source(AOI) / "main.py"
    except FileNotFoundError:
        return AOI / "main.py"


def main_processes() -> list:
    """This checkout's running main.py processes (the venv launcher at the top)."""
    from src.utils.aoitalk_processes import main_processes as find

    return find(main_entry())


def serving_main_processes(*, stage: str) -> list:
    """Require a single serving root, including a Windows venv redirector."""
    from types import SimpleNamespace
    from src.utils.aoitalk_processes import boot_members

    try:
        candidates = main_processes()
        if len(candidates) == 1:
            root = candidates[0]
            members = boot_members(root, main_entry())

            def owns_pid(pid):
                return root.is_running() and any(
                    member.pid == pid and member.is_running() for member in members
                )

            owner = SimpleNamespace(owns_pid=owns_pid)
            ports = (3000, NEXT_PORT) if stage == "verify" else (3000,)
            if all(windows_supervisor.listener_owned(port, owner) for port in ports):
                return candidates
    except Exception as error:
        raise Abort(stage, "起動プロセスの所有権を確認できません",
                    code=3 if stage == "verify" else 2, error=type(error).__name__) from error
    raise Abort(stage, "3000 の所有者をこの環境の main.py と照合できません",
                code=3 if stage == "verify" else 2)


def ensure_ports_owned_by_aoitalk() -> None:
    """Refuse ONLY when port 3000 or 3002 is held by a non-AoiTalk program."""
    from types import SimpleNamespace
    from src.utils.aoitalk_processes import boot_members

    busy_ports = [port for port in (3000, NEXT_PORT) if listening(port)]
    if not busy_ports:
        return
    try:
        candidates = main_processes()
        if not candidates:
            raise Abort("pre", f"ポート {busy_ports} を AoiTalk 以外のプログラムが使用中です", code=2,
                        **diagnose_start_failure())
        member_pids: set[int] = set()
        for root in candidates:
            if not root.is_running():
                continue
            for member in boot_members(root, main_entry()):
                if member.is_running():
                    member_pids.add(member.pid)
        owner = SimpleNamespace(owns_pid=lambda pid: pid in member_pids)
        foreign = [port for port in busy_ports if not windows_supervisor.listener_owned(port, owner)]
    except Abort:
        raise
    except Exception as error:
        raise Abort("pre", f"ポート {busy_ports} の所有者を確認できません", code=2,
                    error=type(error).__name__) from error
    if foreign:
        raise Abort("pre", f"ポート {foreign} を AoiTalk 以外のプログラムが使用中です", code=2,
                    **diagnose_start_failure())


def kill_main(processes: list, reason: str) -> None:
    from src.utils.aoitalk_processes import BootIdentityError, kill_tree

    for process in processes:
        try:
            kill_tree(process, main_py=main_entry())
        except BootIdentityError as error:
            raise Abort("stop", "プロセスの所有権を再確認できないため終了しません",
                        code=3, pid=process.pid) from error
    emit("stop", forced=True, reason=reason, pids=[process.pid for process in processes])


def app_log() -> Path | None:
    from src.utils.aoitalk_processes import newest_app_log

    return newest_app_log(AOI / "main.py")


def last_boot_failure() -> dict | None:
    log = app_log()
    if log is None:
        return None
    try:
        with log.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 60000))
            tail = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    errors = [line.strip() for line in tail.splitlines()
              if re.match(r"^[\w.]*(Error|Exception|AlreadyRunning): ", line.strip())]
    return {"log": str(log), "error": errors[-1][:500]} if errors else None


def diagnose_start_failure() -> dict:
    from src.utils.owned_launch import port_holders

    try:
        holders = port_holders(3000, NEXT_PORT)
    except Exception:  # noqa: BLE001
        holders = None
    return {"last_boot_failure": last_boot_failure(), "port_holders": holders}


def cleanup_leftovers() -> dict:
    from src.utils.aoitalk_processes import boot_is_starting

    report: dict = {"main_killed": [], "main_starting": [], "frontend": None}
    leftover = main_processes()
    starting = [process for process in leftover if boot_is_starting(process, main_entry())]
    stale = [process for process in leftover if process not in starting]
    report["main_starting"] = [process.pid for process in starting]
    if stale:
        kill_main(stale, "leftover")
        report["main_killed"] = [process.pid for process in stale]
    try:
        from src.utils.frontend_launch import reap_stale_frontend

        reaped = reap_stale_frontend(AOI, NEXT_PORT)
        report["frontend"] = {"outcome": reaped.outcome, "killed": reaped.termination.killed,
                              "survivors": reaped.termination.survivors,
                              "not_ours": reaped.termination.skipped,
                              "kept": reaped.termination.kept}
    except Exception as exc:  # noqa: BLE001
        report["frontend"] = {"error": type(exc).__name__}
    if report["main_killed"] or (report["frontend"] or {}).get("killed") or (report["frontend"] or {}).get("kept"):
        emit("cleanup", **report)
    return report


def boot_fingerprint():
    from src.utils.aoitalk_processes import boot_progress_fingerprint
    from src.utils.frontend_launch import frontend_launcher_pids

    return boot_progress_fingerprint(
        main_processes(), main_entry(), log=app_log(),
        frontend_pids=frontend_launcher_pids(AOI, NEXT_PORT),
    )


def wait_progressing_boot(old_boot_id: str | None) -> tuple[str | None, dict]:
    from src.utils.owned_launch import wait_while_progressing

    def new_boot() -> str | None:
        check_boot()
        current = health()
        boot_id = current.get("boot_id") if current else None
        return str(boot_id) if boot_id and boot_id != old_boot_id else None

    result = wait_while_progressing(
        new_boot, boot_fingerprint, alive=lambda: bool(main_processes()),
        stall_seconds=START_STALL_SECONDS, ceiling_seconds=START_CEILING_SECONDS,
        poll_seconds=BOOT_POLL_SECONDS,
    )
    info = {"reason": result.reason, "waited_seconds": round(result.waited_seconds),
            "idle_seconds": round(result.idle_seconds)}
    if result.value is None or result.waited_seconds >= 5:
        emit("start", boot_wait=info)
    return result.value, info


def force_stop(processes: list | None = None) -> None:
    owned = main_processes() if processes is None else processes
    alive = [process for process in owned if process.is_running()]
    if alive:
        kill_main(alive, "immediate_restart")
    elif listening(3000):
        raise Abort("stop", "3000 を持つ 41 の main.py が見つからないため、停止しません", code=2)


def wait_stopped(processes: list) -> None:
    deadline = time.monotonic() + FORCE_EXIT_GRACE_SECONDS
    while listening(3000) or listening(3002):
        if time.monotonic() >= deadline:
            force_stop(processes)
            deadline = time.monotonic() + FORCE_PORT_WAIT_SECONDS
            while listening(3000) or listening(3002):
                if time.monotonic() >= deadline:
                    raise Abort("stop", "強制停止後も3000/3002が閉じません", code=3,
                                **diagnose_start_failure())
                time.sleep(2)
            break
        time.sleep(1)
    exit_deadline = time.monotonic() + min(MAIN_EXIT_WAIT_SECONDS, FORCE_EXIT_GRACE_SECONDS)
    alive = [process for process in processes if process.is_running()]
    while alive and time.monotonic() < exit_deadline:
        time.sleep(1)
        alive = [process for process in alive if process.is_running()]
    if alive:
        kill_main(alive, "outlived_shutdown")
        alive = [process for process in alive if process.is_running()]
        if alive:
            raise Abort("stop", "強制停止後も旧 main が終了していません", code=3,
                        pids=[process.pid for process in alive])
    emit("stop", ok=True)


def powershell(command: str, *, timeout: float = 60) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", command],
            cwd=AOI, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
            creationflags=windows_supervisor.HIDDEN,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _is_launcher(process) -> bool:
    name = (process.info.get("name") or "").lower()
    if name == "aoitalk-launcher.exe":
        if "--verify-only" in process.cmdline()[1:]:
            return False
        exe = Path(os.path.normcase(os.path.normpath(process.exe())))
        return (exe.parent.parent == Path(os.path.normcase(os.path.normpath(native_bins.store(AOI))))
                and re.fullmatch("[0-9a-f]{64}", exe.parent.name) is not None)
    if name not in ("powershell.exe", "pwsh.exe", "python.exe", "pythonw.exe"):
        return False
    args = list(process.cmdline()[1:])
    if name in ("powershell.exe", "pwsh.exe"):
        while args and args[0].lower() in ("-noprofile", "-noninteractive", "-executionpolicy"):
            count = 2 if args[0].lower() == "-executionpolicy" else 1
            del args[:count]
        if len(args) < 2 or args.pop(0).lower() != "-file":
            return False
        script, flags = Path(args[0]), {arg.lower() for arg in args[1:]}
        if flags & {"-verifyonly", "-publicsettings"}:
            return False
        if script.name.lower() == LAUNCHER_SCRIPT.lower():
            expected = GW / "scripts" / LAUNCHER_SCRIPT
        elif script.name.lower() == "start_aoitalk_native.ps1" and "-unifiedconsole" in flags:
            expected = AOI / "scripts" / "start_aoitalk_native.ps1"
        else:
            return False
    else:
        while args and args[0] in ("-I", "-B", "-u"):
            del args[0]
        if not args or "--verify-only" in args:
            return False
        script = Path(args[0])
        if script.name.lower() != "start_native.py":
            return False
        expected = AOI / "scripts" / "start_native.py"
    if not script.is_absolute():
        script = Path(process.cwd()) / script
    script = Path(os.path.normpath(script))
    if expected.parent == AOI / "scripts" and script.parent.name == "scripts":
        return home_for(script.parent.parent) == AOI
    return script == expected


def launcher_processes() -> list | None:
    import psutil

    found = []
    try:
        for process in psutil.process_iter(["name"]):
            try:
                if _is_launcher(process):
                    found.append(process)
            except (psutil.Error, OSError):
                continue
    except (psutil.Error, OSError):
        return None
    return found


def launcher_pids() -> list[int] | None:
    processes = launcher_processes()
    return None if processes is None else [process.pid for process in processes]


def kill_launchers(*, started_before: float | None) -> None:
    import psutil
    from src.utils.aoitalk_processes import own_lineage

    keep = own_lineage()
    killed = []
    for process in launcher_processes() or []:
        try:
            if process.pid in keep or (
                    started_before is not None and process.create_time() > started_before):
                continue
            process.kill()
        except (psutil.Error, OSError):
            continue
        killed.append(process)
    if killed:
        psutil.wait_procs(killed, timeout=FORCE_EXIT_GRACE_SECONDS)
        emit("start", forced_launchers=[process.pid for process in killed])


def _gateway_common() -> str:
    helper = str(GW / "scripts" / "Gateway.Common.ps1").replace("'", "''")
    return f"$ErrorActionPreference = 'Stop'; . '{helper}'; Initialize-GatewayRuntime; "


def service_listeners() -> dict[str, dict[int, int]]:
    from urllib.parse import urlsplit

    registry = json.loads((GW / "supervisor" / "services.json").read_text(encoding="utf-8"))
    result = powershell(
        "Get-NetTCPConnection -State Listen | Select-Object LocalPort, OwningProcess | ConvertTo-Json -Compress"
    )
    owners: dict[int, int] = {}
    if result is not None and result.returncode == 0 and result.stdout.strip():
        rows = json.loads(result.stdout)
        for row in rows if isinstance(rows, list) else [rows]:
            owners.setdefault(int(row["LocalPort"]), int(row["OwningProcess"]))
    snapshot = {}
    for service in registry.get("services", []):
        origins = [service.get("upstreamOrigin")] + [
            upstream.get("origin") for upstream in (service.get("upstreams") or {}).values()
        ]
        ports = sorted({urlsplit(origin).port for origin in origins if origin} - {None})
        snapshot[service["id"]] = {port: owners[port] for port in ports if port in owners}
    return snapshot


def supervisor_healthy() -> bool:
    status, body = http_json(SUPERVISOR_HEALTH_URL, timeout=5)
    return (status == 200 and isinstance(body, dict) and body.get("ok") is True
            and body.get("app") == "service-supervisor")


def replace_supervisor() -> None:
    """Swap the 85 supervisor while 41 is stopped."""
    recovery = (f"タスク {SUPERVISOR_TASK} を開始し、/__supervisor/healthz を確認してから "
                f"{START_ONLY_COMMAND} を実行してください")
    if listening(3000) or listening(NEXT_PORT) or main_processes():
        raise Abort("supervisor", "41 の停止を確認できないため Supervisor は入れ替えません",
                    code=EXIT_START_BLOCKED)
    before = service_listeners()
    result = powershell(
        _gateway_common()
        + "$o = Get-GatewaySupervisorPortOwner; "
        "$old = if ($null -ne $o) { [int]$o.OwningProcess } else { 0 }; "
        "$p = $null; if ($old -gt 0) { "
        "$p = Get-Process -Id $old -ErrorAction Stop; $null = $p.Handle; "
        "if ($p.HasExited -or -not (Test-GatewaySupervisorProcess -ProcessId $old)) { exit 3 } }; "
        "Stop-GatewaySupervisor | Out-Null; "
        "$forced = $false; "
        "if ($null -ne $p -and -not $p.WaitForExit(15000)) { "
        "if (-not (Test-GatewaySupervisorProcess -ProcessId $old)) { exit 3 }; "
        "$p.Kill(); $forced = $true; if (-not $p.WaitForExit(5000)) { exit 5 } }; "
        f"Start-ScheduledTask -TaskName '{SUPERVISOR_TASK}'; "
        "[pscustomobject]@{ old_pid = $old; forced = $forced } | ConvertTo-Json -Compress",
        timeout=120,
    )
    if result is None or result.returncode != 0:
        raise Abort("supervisor", "supervisor を入れ替えられませんでした", code=EXIT_START_BLOCKED,
                    returncode=getattr(result, "returncode", None), recovery=recovery)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    stopped = json.loads(lines[-1]) if lines else {}
    deadline = time.monotonic() + 60
    while not supervisor_healthy():
        if time.monotonic() >= deadline:
            raise Abort("supervisor", "新しい supervisor の healthz が ok になりません",
                        code=EXIT_START_BLOCKED, recovery=recovery)
        time.sleep(1)
    after = service_listeners()
    lost = sorted(sid for sid, ports in before.items() if ports and after.get(sid) != ports)
    emit("supervisor", ok=True, old_pid=stopped.get("old_pid"), forced=stopped.get("forced"),
         services={sid: {"before": before[sid], "after": after.get(sid, {})} for sid in before},
         lost=lost)


def new_boot_of(launchers: list[int], old_boot_id: str | None) -> str | None:
    current = health()
    boot_id = current.get("boot_id") if current else None
    if not boot_id or boot_id == old_boot_id:
        return None
    parents = set()
    for process in main_processes():
        try:
            parents.add(process.ppid())
        except Exception:  # noqa: BLE001
            continue
    return str(boot_id) if parents & set(launchers) else None


_failure_marker: Path | None = None


def watch_boot(source: Path) -> None:
    global _failure_marker
    _failure_marker = source.with_suffix(".failed")
    _failure_marker.unlink(missing_ok=True)


def check_boot() -> None:
    if _failure_marker is None or not _failure_marker.exists():
        return
    detail = _failure_marker.read_text(encoding="utf-8", errors="replace").strip()
    raise Abort("start", detail or "Web の起動に失敗しました", code=EXIT_START_BLOCKED,
                error_code="backend_exit", log=str(app_log() or ""))


def wake_supervisor():
    result = []

    def post():
        result.append(http_json(SUPERVISOR_URL, method="POST", headers=SUPERVISOR_HEADERS, timeout=180))

    thread = threading.Thread(target=post, daemon=True)
    thread.start()
    while thread.is_alive():
        check_boot()
        thread.join(0.25)
    check_boot()
    return result[0]


def recover(boot_id, candidate, fallback, original):
    """Rollback to the previous working generation when the new boot fails."""
    try:
        with startup_gate(), prepared_generation(fallback) as selection:
            current = native._pointer(AOI)["current"]
            if current not in (candidate, original["current"]):
                return
            running = health()
            if running:
                if (running.get("boot_id") == boot_id or running.get("native_generation") != candidate
                        or http_json(LOGIN_URL, timeout=5)[0] == 200):
                    return
                processes = serving_main_processes(stage="pre")
            else:
                processes = main_processes()
            if processes:
                if current != candidate or (not running and listening(3000)):
                    raise Abort("swap", "復旧前に別の起動を検出しました")
                kill_main(processes, "failed_boot")
                wait_stopped(processes)
            if listening(3000) or listening(NEXT_PORT):
                raise Abort("swap", "復旧ポートが使用中です")
            source = runtime_snapshot._source_of(AOI, fallback)
            watch_boot(source)
            prior = original["previous"] if original["current"] == fallback else None
            selection.select(prior)
        emit("start", rollback=fallback)
        if windows_supervisor.request_backend() != 0:
            raise Abort("start", "復旧用の起動依頼に失敗しました")
        asyncio.run(verify(boot_id, generation=fallback))
        http_json(SUPERVISOR_URL, headers=SUPERVISOR_HEADERS)
        emit("done", ok=False, restored=True, generation=fallback)
    except Exception as error:
        emit("start", ok=False, restored=False, generation=fallback,
             reason=error.reason if isinstance(error, Abort) else type(error).__name__)


def wait_launcher_exited(old_boot_id: str | None = None) -> str | None:
    cutoff = _stopped_at_wall if _stopped_at_wall is not None else time.time()
    started = time.monotonic()
    deadline = started + LAUNCHER_EXIT_WAIT_SECONDS
    pids = launcher_pids()
    while pids and time.monotonic() < deadline:
        check_boot()
        boot_id = new_boot_of(pids, old_boot_id)
        if boot_id:
            emit("start", launcher_of_new_boot=pids, boot_id=boot_id)
            return boot_id
        if time.monotonic() - started >= LAUNCHER_FORCE_WAIT_SECONDS:
            kill_launchers(started_before=cutoff)
        time.sleep(2)
        pids = launcher_pids()
    if pids:
        boot_id = new_boot_of(pids, old_boot_id)
        if boot_id:
            emit("start", launcher_of_new_boot=pids, boot_id=boot_id)
            return boot_id
        if main_processes():
            boot_id, _ = wait_progressing_boot(old_boot_id)
            if boot_id:
                return boot_id
            kill_main(main_processes(), "hung_boot")
        kill_launchers(started_before=None)
        pids = launcher_pids()
    if pids:
        raise Abort("start", f"前の launcher ({LAUNCHER_SCRIPT}) が終了しません",
                    code=EXIT_START_BLOCKED, pids=pids,
                    recovery=f"PID {pids} の終了を確認してから {START_ONLY_COMMAND} を実行してください")
    emit("start", launcher_exited=True)
    return None


def wait_supervisor_saw_stop() -> None:
    deadline = time.monotonic() + 60
    state = None
    while time.monotonic() < deadline:
        check_boot()
        _status, body = http_json(SUPERVISOR_URL, headers=SUPERVISOR_HEADERS)
        state = body.get("state") if isinstance(body, dict) else None
        if state in ("stopped", "failed"):
            return
        time.sleep(2)
    emit("start", supervisor_state=state, note="supervisor が停止をまだ見ていません")


def wait_new_boot(old_boot_id: str | None) -> str | None:
    deadline = time.monotonic() + NEW_BOOT_WAIT_SECONDS
    while True:
        check_boot()
        current = health()
        boot = (current or {}).get("boot_id")
        if isinstance(boot, str) and boot.strip() and boot != old_boot_id:
            return boot
        if time.monotonic() >= deadline:
            return None
        time.sleep(2)


def start_via_supervisor(old_boot_id: str | None = None, *, force_replace_supervisor: bool = False) -> None:
    """Start 41 through the supervisor; replace supervisor automatically if unresponsive."""
    boot_id = wait_launcher_exited(old_boot_id)
    if boot_id:
        emit("start", ok=True, attempt=0, boot_id=boot_id, supervisor_replaced=False)
        return
    if force_replace_supervisor or not supervisor_healthy():
        emit("supervisor", action="auto_replace",
             reason="forced" if force_replace_supervisor else "unhealthy")
        replace_supervisor()

    code = body = None
    for attempt in range(1, START_ATTEMPTS + 1):
        wait_supervisor_saw_stop()
        code, body = wake_supervisor()
        deadline = time.monotonic() + 240
        while code == 202 and time.monotonic() < deadline:
            check_boot()
            time.sleep(2)
            code, body = http_json(SUPERVISOR_URL, headers=SUPERVISOR_HEADERS)
        if code == 200:
            boot_id = wait_new_boot(old_boot_id)
            if boot_id:
                emit("start", ok=True, attempt=attempt, boot_id=boot_id)
                return
            emit("start", ok=False, attempt=attempt, retrying=True,
                 reason="supervisor は ready を返したが、新しい boot が出ません")
            continue
        error = body.get("error_code") if isinstance(body, dict) else None
        if code in (None, 202) or error in SLOW_START_CODES:
            boot_id, boot_wait = wait_progressing_boot(old_boot_id)
            if boot_id:
                emit("start", ok=True, attempt=attempt, boot_id=boot_id, slow_start=boot_wait)
                return
        if not isinstance(body, dict) or body.get("retry_exhausted") is not False:
            break
        emit("start", ok=False, attempt=attempt, error_code=error, retrying=True)
        time.sleep(max(2.0, (body.get("retry_after_ms") or 0) / 1000 + 1))
    error = body.get("error_code") if isinstance(body, dict) else None
    raise Abort(
        "start", f"supervisor から起動できませんでした (HTTP {code}, {error or 'no_response'})",
        code=EXIT_START_BLOCKED, error_code=error,
        log=str(GW / "runtime" / "logs" / "supervisor-at.err.log"),
        **diagnose_start_failure(),
    )


async def verify(old_boot_id: str | None, *, generation: str | None = None) -> None:
    from aoitalk_plugin import aoitalk_manage

    current = None
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        check_boot()
        current = health()
        boot = (current or {}).get("boot_id")
        if isinstance(boot, str) and boot.strip() and boot != old_boot_id:
            break
        time.sleep(2)
    else:
        raise Abort("verify", "新しい boot の health を確認できません", code=3)
    if generation is not None and current.get("native_generation") != generation:
        raise Abort("verify", "起動した実行世代が選択した候補と一致しません", code=3,
                    expected_generation=generation, boot_id=current.get("boot_id"))
    login_status, _ = http_json(LOGIN_URL, timeout=15)

    async def call(client):
        response = await client.http.get("/api/admin/restart")
        return {"status": response.status_code}

    login_deadline = time.monotonic() + 360
    while True:
        try:
            serving_main_processes(stage="verify")
            admin = (await operator_session(call)).get("status")
        except aoitalk_manage.ManageError as exc:
            admin = exc.code
            wait = min(max(exc.retry_after or 30, 5), 120)
            if admin == "rate_limited" and time.monotonic() + wait < login_deadline:
                time.sleep(wait)
                continue
        break
    final = health()
    ok = (login_status == 200 and admin == 200 and bool(final)
          and final.get("boot_id") == current.get("boot_id")
          and (generation is None or final.get("native_generation") == generation))
    emit("verify", ok=ok, boot_id=current.get("boot_id"), native_generation=generation,
         login_page=login_status, admin_login=admin)
    if not ok:
        raise Abort("verify", "ログイン確認に失敗しました", code=3)


def retry_plan(exc: Abort) -> dict | None:
    if exc.detail.get("error_code") not in RETRYABLE_START_CODES or health() is not None:
        return None
    try:
        cleanup = cleanup_leftovers()
    except Exception:  # noqa: BLE001
        return None
    if cleanup["main_starting"]:
        return None
    if listening(3000) or listening(NEXT_PORT):
        return None
    return cleanup


def start_and_verify(old_boot_id: str | None, *, generation: str | None = None) -> None:
    """Start and verify; auto-replace supervisor once on retryable failure."""
    try:
        start_via_supervisor(old_boot_id)
    except Abort as exc:
        cleanup = retry_plan(exc)
        if cleanup is None:
            raise
        emit("start", ok=False, reason=exc.reason, retry="replace_supervisor", cleanup=cleanup,
             **diagnose_start_failure())
        start_via_supervisor(old_boot_id, force_replace_supervisor=True)
    try:
        asyncio.run(verify(old_boot_id, generation=generation))
    except Abort as exc:
        if exc.stage != "verify" or health() is not None or listening(3000):
            raise
        try:
            cleanup = cleanup_leftovers()
        except Exception:  # noqa: BLE001
            raise exc
        if cleanup["main_starting"] or listening(3000) or listening(NEXT_PORT):
            raise
        emit("verify", ok=False, reason=exc.reason, retry="start_only", cleanup=cleanup)
        start_via_supervisor(old_boot_id)
        asyncio.run(verify(old_boot_id, generation=generation))


async def handoff_restart(boot_id: str) -> None:
    async def submit(client):
        response = await client.http.post("/api/admin/restart", headers={"x-aoitalk-restart-boot": boot_id})
        if response.status_code != 200 or response.json().get("managed") is not True:
            raise Abort("reserve", "外部再起動の受付を確認できません", code=3)
        return {"accepted": True}

    await operator_session(submit)
    emit("reserve", accepted=True, boot_id=boot_id, verify_args=["--verify-after", boot_id])


def update_already_live(candidate: str, revision: str, running: dict | None) -> bool:
    """Whether the healthy serving generation already is this build of the current main.

    Call under restart_lock. Any doubt means False, so the restart goes ahead.
    """
    return (
        running is not None
        and running.get("native_generation") == candidate
        and native._pointer(AOI).get("current") == candidate
        and main_revision_safe() == revision
        and http_json(LOGIN_URL, timeout=5)[0] == 200
    )


def _switch_and_start(
    candidate: str,
    fallback: str | None,
    *,
    expected_web_boot: str | None = None,
    update_revision: str | None = None,
) -> tuple[bool, str | None, str | None, dict | None]:
    """Perform stop/swap/start/verify under restart_lock.

    ``update_revision`` is set by ``--update`` only: another restart may have put the
    same build live while this one waited. Every other mode always restarts.

    Returns ``(already_restarted, old_boot_id, new_boot_id, original_pointer)``.
    """
    global _stopped_at_wall
    with runtime_snapshot.restart_lock(AOI):
        current_health = health()
        old_boot_id = (current_health or {}).get("boot_id")
        if expected_web_boot is not None and old_boot_id and old_boot_id != expected_web_boot:
            emit("done", ok=True, already_restarted=True, boot_id=old_boot_id,
                 expected_boot_id=expected_web_boot)
            return True, old_boot_id, old_boot_id, None

        ensure_ports_owned_by_aoitalk()

        if update_revision is not None and update_already_live(candidate, update_revision, current_health):
            emit("update", action="skipped", reason="already_live", generation=candidate,
                 revision=update_revision)
            return True, old_boot_id, old_boot_id, None

        original = native._pointer(AOI)
        previous = original.get("current")
        if previous == candidate:
            previous = original.get("previous")

        # The launcher acquires the same gate and generation lock before boot.
        with startup_gate() as gate, prepared_generation(candidate) as selection:
            processes = main_processes()
            if processes:
                force_stop(processes)
                wait_stopped(processes)
            elif listening(3000) or listening(NEXT_PORT):
                ensure_ports_owned_by_aoitalk()
            _stopped_at_wall = time.time()
            if gate is not None:
                gate["stopped_at"] = time.monotonic()
            watch_boot(runtime_snapshot._source_of(AOI, candidate))
            select_generation(selection, previous=previous)

        try:
            start_and_verify(old_boot_id, generation=candidate)
        except Abort as exc:
            if exc.stage in ("start", "verify") and fallback and fallback != candidate:
                recover(old_boot_id, candidate, fallback, original)
            raise
        final = health()
        return False, old_boot_id, (final or {}).get("boot_id"), original


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--handoff", metavar="BOOT_ID", help="管理者認証後に外部へ再起動を依頼して受付時に戻る")
    choice.add_argument("--verify-after", metavar="BOOT_ID", help="指定した旧bootからの復帰検証だけを行う")
    choice.add_argument("--update", action="store_true",
                        help="main の最新を低優先度でビルドしてから切替用ロックで再起動する")
    parser.add_argument("--web-request", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--start-only", action="store_true",
                        help="停止中の 41 を supervisor から起動して確認だけ行う（終了コード 4 の復旧用）")
    args = parser.parse_args()

    if args.handoff or args.verify_after:
        if args.web_request or args.start_only or args.update:
            parser.error("引継ぎ・復帰検証に他のオプションは指定できません")
    if args.web_request and (args.start_only or args.update):
        parser.error("Web再起動では正規の即時再起動のみ利用できます")
    if args.start_only and args.update:
        parser.error("--start-only と --update は併用できません")

    record_execution(
        "handoff" if args.handoff is not None else "verify_after" if args.verify_after is not None
        else "update" if args.update else "start_only" if args.start_only
        else "web_request" if args.web_request else "immediate"
    )

    stage = "pre"
    boot_id = fallback = candidate = None
    original = None
    try:
        if args.verify_after is not None or args.handoff is not None:
            try:
                old = str(uuid.UUID(args.verify_after or args.handoff or ""))
            except ValueError:
                raise Abort("pre", "旧boot IDが不正です") from None
            if args.verify_after is not None:
                asyncio.run(verify(old))
            else:
                if (health() or {}).get("boot_id") != old:
                    raise Abort("pre", "再起動対象のbootが変わりました")
                asyncio.run(handoff_restart(old))
            return 0

        expected_web_boot = read_web_request() if args.web_request else None
        if expected_web_boot is not None:
            current_health = health()
            current_boot = (current_health or {}).get("boot_id")
            if current_boot and current_boot != expected_web_boot:
                emit("done", ok=True, already_restarted=True, boot_id=current_boot,
                     expected_boot_id=expected_web_boot)
                return 0

        if args.start_only:
            ensure_ports_owned_by_aoitalk()
            env = native_environment()
            start_native.launcher_exe(AOI)
            candidate = native.resolve_runtime(root=AOI, environ=env).generation
            cleanup = cleanup_leftovers()
            stage = "start"
            original = native._pointer(AOI)
            fallback = original.get("previous")
            with runtime_snapshot.restart_lock(AOI):
                if cleanup["main_starting"]:
                    emit("start", waiting="boot_in_progress", pids=cleanup["main_starting"])
                    boot_id, _ = wait_progressing_boot(None)
                    if not boot_id:
                        raise Abort("start", "進行中の起動が完了しません", code=EXIT_START_BLOCKED)
                    asyncio.run(verify(None, generation=candidate))
                else:
                    watch_boot(runtime_snapshot._source_of(AOI, candidate))
                    start_and_verify(None, generation=candidate)
            emit("done", ok=True, generation=candidate, mode="start_only")
            return 0

        if args.update:
            stage = "build"
            built = run_update_build()
            if built is None:
                emit("done", ok=True, mode="update_skipped", reason="build_already_running")
                return 0
            candidate, fallback, candidate_rev = built
            stage = "start"
            already, boot_id, new_boot_id, original = _switch_and_start(
                candidate, fallback, expected_web_boot=None, update_revision=candidate_rev,
            )
            emit("done", ok=True, generation=candidate, revision=candidate_rev,
                 boot_id=new_boot_id, mode="update", already_restarted=already)
            return 0

        # Immediate restart (default, no args, and Web UI button): NEVER build.
        stage = "pre"
        env = native_environment()
        main_rev = main_revision_safe()
        candidate, fallback, candidate_rev = select_existing_generation(env, target_revision=main_rev)
        emit("select", generation=candidate, revision=candidate_rev, main_revision=main_rev, fallback=fallback)

        stage = "start"
        already, boot_id, new_boot_id, original = _switch_and_start(
            candidate, fallback, expected_web_boot=expected_web_boot,
        )
        emit("done", ok=True, generation=candidate, revision=candidate_rev,
             boot_id=new_boot_id, mode="immediate", already_restarted=already)

        if main_rev and candidate_rev and main_rev != candidate_rev:
            try:
                spawn_update_detached(main_rev)
            except Exception as exc:  # noqa: BLE001 - never fail an already-completed restart
                emit("update", action="spawn_failed", error=type(exc).__name__)
        return 0
    except Abort as exc:
        emit(exc.stage, ok=False, reason=exc.reason, **exc.detail)
        return exc.code
    except Exception as exc:  # noqa: BLE001
        emit(stage, ok=False, reason=type(exc).__name__)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
