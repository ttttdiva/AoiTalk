"""Dedicated Muse browser sign-in and authentication epoch refresh.

No provider output or credential material is exposed at this boundary.
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
from datetime import datetime, timezone
import functools
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import uuid

from src.runtime_paths import HOME_ROOT
from .muse_existing_auth import inspect_existing_muse_auth
from .muse_reset_service import official_assigned_vm
from .muse_reset_files import MuseResetFiles
from .muse_reset_store import read_muse_target, compare_and_swap_muse_target
from .shared_resources.muse import MusePreconditionError, muse_section

_task = None
_login_page = None
_lock = asyncio.Lock()
_last_failure = 0.0
_runtime_config = None
_session_factory = None
_shared_runtime = None
_grant_deadline = contextvars.ContextVar("muse_sign_in_grant_deadline", default=None)
_MESSAGES = {
    "unknown": "サインイン状態を確認していません。",
    "signing_in": "サインインの完了を待っています。",
    "sign_in_required": "Muse にサインインしてください。",
    "ok": "サインイン済みです。",
}


def register_config(config, *, session_factory=None, runtime=None) -> None:
    global _runtime_config, _session_factory, _shared_runtime
    _runtime_config = config
    _session_factory = session_factory
    _shared_runtime = runtime


@functools.lru_cache(maxsize=8)
def _data_root_for(configured: str | None) -> Path:
    root = Path(configured or HOME_ROOT / "data")
    if not root.is_absolute():
        root = HOME_ROOT / root
    return root.resolve()


def _data_root() -> Path:
    return _data_root_for(os.environ.get("AOITALK_DATA_DIR"))


def _state_path() -> Path:
    return _data_root() / "muse" / "sign_in_state.json"


# The last parsed state file: (path, st_mtime_ns, st_size) -> (status, checked_at).
_state_cache: tuple[tuple[str, int, int], tuple[str, str | None]] | None = None


def _file_key(path: Path) -> tuple[str, int, int]:
    info = os.stat(path)
    return str(path), info.st_mtime_ns, info.st_size


def _save(status: str) -> dict:
    global _state_cache
    value = {"status": status, "checked_at": datetime.now(timezone.utc).isoformat(), "message": _MESSAGES[status]}
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    try:
        _state_cache = (_file_key(path), (status, value["checked_at"]))
    except OSError:
        _state_cache = None
    return value


def _read_state(path: Path) -> tuple[str, str | None]:
    """Parse the state file, reusing the last result while the file is unchanged."""
    global _state_cache
    key = _file_key(path)
    if _state_cache is not None and _state_cache[0] == key:
        return _state_cache[1]
    value = json.loads(path.read_text(encoding="utf-8"))
    status = value.get("status")
    if status not in _MESSAGES:
        raise ValueError()
    checked = value.get("checked_at")
    if isinstance(checked, str):
        try:
            checked = datetime.fromisoformat(checked).isoformat()
        except ValueError:
            checked = None
    else:
        checked = None
    _state_cache = (key, (status, checked))
    return status, checked


def state() -> dict:
    try:
        status, checked = _read_state(_state_path())
        if status == "signing_in" and (_task is None or _task.done()):
            return _save("unknown")
        return {"status": status, "checked_at": checked, "message": _MESSAGES[status]}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"status": "unknown", "checked_at": None, "message": _MESSAGES["unknown"]}


def mark_sign_in_required() -> dict:
    return _save("sign_in_required")


def _profile() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    return Path(local) / "AoiTalk" / "muse-web-profile" if local else Path.home() / ".aoitalk" / "muse-web-profile"


def _restore_login_window() -> None:
    """Restore only the Muse profile's own Chrome window on the current desktop."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    import psutil

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    session = wintypes.DWORD()
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        return
    profile = os.path.normcase(os.path.abspath(str(_profile())))
    pids = set()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if (proc.info["name"] or "").lower() not in {"chrome.exe", "msedge.exe", "chromium.exe"}:
                continue
            args = proc.info["cmdline"] or []
            if any(arg.startswith("--type=") for arg in args):
                continue
            if not any(arg.startswith("--user-data-dir=") and
                       os.path.normcase(os.path.abspath(arg.split("=", 1)[1].strip('"'))) == profile
                       for arg in args):
                continue
            candidate_session = wintypes.DWORD()
            if kernel32.ProcessIdToSessionId(proc.pid, ctypes.byref(candidate_session)) and candidate_session.value == session.value:
                pids.add(proc.pid)
        except (OSError, psutil.Error):
            continue
    if not pids:
        return

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            name = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, name, len(name))
            if name.value == "Chrome_WidgetWin_1":
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                if not user32.SetForegroundWindow(hwnd):
                    user32.FlashWindow(hwnd, True)
                return False
        return True
    user32.EnumWindows(visit, 0)


async def _show_login_page(page) -> None:
    # Background quota checks must never call this method.
    try:
        await page.bring_to_front()
        await asyncio.to_thread(_restore_login_window)
    except Exception:
        # A closed tab or OS focus restrictions do not change auth status.
        pass


async def _launch(headless: bool, *, quota_page: bool = False):
    from ..llm.chatgpt_web_provider import _director_launch_options, _start_playwright
    profile = _profile()
    profile.mkdir(parents=True, exist_ok=True)
    playwright = await _start_playwright()
    try:
        options = _director_launch_options()
        options["headless"] = headless
        context = await playwright.chromium.launch_persistent_context(user_data_dir=str(profile), **options)
        if quota_page:
            page = await context.new_page()
            await page.goto("https://muse.ai/", wait_until="domcontentloaded", timeout=5000)
        else:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto("https://muse.ai/")
            if not headless:
                await _show_login_page(page)
        return playwright, context, page
    except BaseException:
        await playwright.stop()
        raise


def _netscape(cookies: list[dict]) -> bytes | None:
    rows = []
    found = False
    for cookie in cookies:
        domain = str(cookie.get("domain", ""))
        if domain.lstrip(".").lower() != "muse.ai" and not domain.lstrip(".").lower().endswith(".muse.ai"):
            continue
        name, value = str(cookie.get("name", "")), str(cookie.get("value", ""))
        if any(c in item for item in (domain, name, value, str(cookie.get("path", "/"))) for c in "\t\r\n"):
            continue
        if name == "hatch_sess" and value:
            found = True
        expiry = cookie.get("expires", 0)
        try:
            expiry = max(0, int(expiry))
        except (ValueError, TypeError, OverflowError):
            expiry = 0
        # The CLI ignores comment lines, including the conventional HttpOnly prefix.
        rows.append("\t".join((domain, "TRUE" if domain.startswith(".") else "FALSE", str(cookie.get("path") or "/",), "TRUE" if cookie.get("secure") else "FALSE", str(expiry), name, value)))
    return ("# Netscape HTTP Cookie File\n" + "\n".join(rows) + "\n").encode("utf-8") if found else None


def _executable() -> str:
    if sys.platform == "win32":
        root, parts = os.environ.get("LOCALAPPDATA", ""), ("Scripts", "muse-cli.exe")
    elif sys.platform == "darwin":
        root, parts = str(Path.home() / "Library" / "Application Support"), ("bin", "muse-cli")
    else:
        root, parts = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")), ("bin", "muse-cli")
    if not root or not Path(root).is_absolute():
        raise RuntimeError("Muse CLI unavailable")
    return str(Path(root).joinpath("AoiTalk", "runtimes", "muse-cli", "0.3.2", "venv", *parts))


async def _validate(stage: Path, root: Path) -> bool:
    from .muse_remote_execution import _child_environment, _default_process_runner
    with tempfile.TemporaryDirectory(prefix="muse-sign-in-") as directory:
        home = Path(directory)
        dest = home / ".config" / "muse-cli"
        dest.mkdir(parents=True)
        config = json.loads((root / ".config" / "muse-cli" / "config.json").read_text(encoding="utf-8"))
        # Let the CLI resolve the currently assigned VM from this login.
        config.pop("vm_id", None)
        config["cookies_file"] = str(stage)
        (dest / "config.json").write_text(json.dumps(config), encoding="utf-8")
        result = await _default_process_runner([_executable(), "status"], env=_child_environment(home), cwd=str(home), timeout_seconds=30)
        return result.returncode == 0 and not result.timed_out


def _journal_path() -> Path:
    return HOME_ROOT / "data" / "agent_link.sqlite3"


async def _restore_migration(old: str, new: str, row_ids: list, epoch_keys: list, binding_keys: list) -> None:
    from sqlalchemy import select
    from ..memory.database import get_database_manager
    from ..memory.models import ConversationSession
    from ..jobs.models import AgentJobMuseBinding
    manager = get_database_manager()
    async with await manager.get_session() as db:
        if row_ids:
            result = await db.execute(select(ConversationSession).where(ConversationSession.id.in_(row_ids)).with_for_update())
            for row in result.scalars():
                context = copy.deepcopy(row.context)
                remote = context.get("muse_remote") if isinstance(context, dict) else None
                binding = remote.get("binding") if isinstance(remote, dict) else None
                if isinstance(binding, dict) and binding.get("auth_fingerprint") == new:
                    binding["auth_fingerprint"] = old
                    row.context = context
        if binding_keys:
            result = await db.execute(select(AgentJobMuseBinding).where(AgentJobMuseBinding.binding_key.in_(binding_keys)).with_for_update())
            for row in result.scalars():
                binding = copy.deepcopy(row.binding)
                if isinstance(binding, dict) and binding.get("auth_fingerprint") == new:
                    binding["auth_fingerprint"] = old
                    row.binding = binding
        await db.commit()
    if epoch_keys:
        from ..utils import sqlite_connection
        with sqlite_connection.connect(str(_journal_path()), timeout=5) as db:
            db.executemany("UPDATE muse_chat_thread_epochs SET auth_fingerprint=? WHERE owner_id=? AND chat_id=? AND auth_fingerprint=?", [(old, owner, chat, new) for owner, chat in epoch_keys])
            db.commit()


async def _migrate(old: str, new: str, vm: str, owners: list[str]):
    if not old or old == new:
        return ([], [], [])
    from sqlalchemy import select
    from ..memory.database import get_database_manager
    from ..memory.models import ConversationSession
    from ..jobs.models import AgentJobMuseBinding
    row_ids, epoch_keys, binding_keys = [], [], []
    manager = get_database_manager()
    try:
        async with await manager.get_session() as db:
            result = await db.execute(select(ConversationSession).with_for_update())
            for row in result.scalars():
                context = copy.deepcopy(row.context)
                if not isinstance(context, dict):
                    continue
                remote = context.get("muse_remote")
                binding = remote.get("binding") if isinstance(remote, dict) else None
                if isinstance(binding, dict) and binding.get("auth_fingerprint") == old:
                    binding["auth_fingerprint"] = new
                    row.context = context
                    row_ids.append(row.id)
            result = await db.execute(select(AgentJobMuseBinding).with_for_update())
            for row in result.scalars():
                binding = copy.deepcopy(row.binding)
                if isinstance(binding, dict) and binding.get("auth_fingerprint") == old:
                    binding["auth_fingerprint"] = new
                    row.binding = binding
                    binding_keys.append(row.binding_key)
            await db.commit()
        path = _journal_path()
        if path.exists():
            from ..utils import sqlite_connection
            with sqlite_connection.connect(str(path), timeout=5) as db:
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='muse_chat_thread_epochs'").fetchone()
                if exists:
                    epoch_keys = db.execute("SELECT owner_id, chat_id FROM muse_chat_thread_epochs WHERE auth_fingerprint=?", (old,)).fetchall()
                    db.execute("UPDATE muse_chat_thread_epochs SET auth_fingerprint=? WHERE auth_fingerprint=?", (new, old))
                    db.commit()
        return (row_ids, epoch_keys, binding_keys)
    except BaseException:
        await _restore_migration(old, new, row_ids, epoch_keys, binding_keys)
        raise


async def _commit(stage: Path, target: dict) -> None:
    grant_deadline = _grant_deadline.get()
    bounded = {} if grant_deadline is None else {"grant_deadline": grant_deadline}
    async with muse_section(config=_runtime_config, session_factory=_session_factory, runtime=_shared_runtime, **bounded):
        current = dict(await read_muse_target())
        if current != target:
            raise MusePreconditionError("Muse target changed")
        auth = inspect_existing_muse_auth(target["state_root"])
        cookie = auth.cookie_path
        backup = cookie.with_name(cookie.name + ".bak")
        shutil.copy2(cookie, backup)
        os.replace(stage, cookie)
        files = MuseResetFiles()
        snapshot = None
        written = None
        before_vm = None
        committed = False
        migrated = None
        old_fingerprint = str(target.get("auth_fingerprint") or "")
        try:
            snapshot = await files.read_file(target)
            vm = await asyncio.wait_for(official_assigned_vm(snapshot), timeout=30)
            same_vm = vm == target.get("vm_id")
            if not same_vm:
                before_vm = snapshot
                written = await files.replace_file(snapshot, vm)
                snapshot = written
            updated = copy.deepcopy(target)
            updated.update(vm_id=vm, auth_fingerprint=snapshot.auth.auth_fingerprint, authenticated=True)
            if same_vm:
                migrated = await _migrate(old_fingerprint, snapshot.auth.auth_fingerprint, vm, target.get("allowed_owner_ids") or [])
            # A CAS may keep running in a worker thread after task cancellation.
            # Wait for its definitive result before attempting compensation.
            cas_task = asyncio.create_task(compare_and_swap_muse_target(target, updated))
            try:
                accepted = await asyncio.shield(cas_task)
            except asyncio.CancelledError:
                accepted = await cas_task
                if accepted:
                    committed = True
                    if _runtime_config is not None:
                        _runtime_config.set("remote_targets.muse", copy.deepcopy(updated))
                    return
                raise
            if not accepted:
                raise RuntimeError("Muse target changed")
            committed = True
            if _runtime_config is not None:
                _runtime_config.set("remote_targets.muse", copy.deepcopy(updated))
        except BaseException:
            # Roll back only when the DB is known not to have accepted the update.
            # An exception from CAS can be an uncertain commit; read back first.
            if not committed:
                try:
                    current = dict(await read_muse_target())
                    if current == locals().get("updated"):
                        if _runtime_config is not None:
                            _runtime_config.set("remote_targets.muse", copy.deepcopy(updated))
                        return
                    if current == target:
                        if migrated is not None:
                            await _restore_migration(old_fingerprint, snapshot.auth.auth_fingerprint, *migrated)
                        if written is not None:
                            if not await files.rollback_file(before_vm, written):
                                raise RuntimeError("Muse rollback unavailable")
                        restore = cookie.with_name(".muse-restore-" + uuid.uuid4().hex)
                        try:
                            shutil.copy2(backup, restore)
                            os.replace(restore, cookie)
                        finally:
                            restore.unlink(missing_ok=True)
                except Exception:
                    pass
            raise



async def _attempt(context) -> bool:
    raw = _netscape(await context.cookies())
    if raw is None:
        return False
    target = dict(await read_muse_target())
    auth = inspect_existing_muse_auth(target["state_root"])
    stage = auth.cookie_path.with_name(".muse-sign-in-" + uuid.uuid4().hex + ".tmp")
    try:
        with stage.open("xb") as stream:
            stream.write(raw)
        if not await _validate(stage, auth.state_root):
            return False
        await _commit(stage, target)
        return True
    finally:
        stage.unlink(missing_ok=True)


async def _run_sign_in() -> None:
    global _login_page
    browser = context = page = None
    deadline_token = None
    try:
        async with _lock:
            browser, context, page = await _launch(False)
            _login_page = page
            deadline = time.monotonic() + 900
            # Only this interactive task bounds the wait for the maintenance grant.
            deadline_token = _grant_deadline.set(deadline)
            while time.monotonic() < deadline:
                if page.is_closed():
                    break
                if await _attempt(context):
                    _save("ok")
                    return
                await asyncio.sleep(3)
        _save("sign_in_required")
    except asyncio.CancelledError:
        _save("sign_in_required")
        raise
    except Exception:
        _save("sign_in_required")
    finally:
        if deadline_token is not None:
            _grant_deadline.reset(deadline_token)
        if _login_page is page:
            _login_page = None
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                await browser.stop()
            except Exception:
                pass


async def start_sign_in() -> dict:
    global _task
    if _task is not None and not _task.done():
        if _login_page is not None:
            await _show_login_page(_login_page)
        return state()
    _task = asyncio.create_task(_run_sign_in())
    return _save("signing_in")


async def cancel_sign_in() -> None:
    global _task
    if _task is not None and not _task.done():
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
    _task = None


async def refresh_from_profile() -> bool:
    global _last_failure
    from .shared_resources.muse import pending_job_admission

    # An uncertain send must keep its receipt for history reconciliation.
    # Never queue an exclusive writer behind this very turn.
    if await pending_job_admission() is not None:
        return False
    async with _lock:
        if time.monotonic() - _last_failure < 600 and _last_failure:
            return False
        browser = context = None
        try:
            browser, context, _ = await _launch(True)
            await asyncio.sleep(10)
            if await _attempt(context):
                _last_failure = 0.0
                _save("ok")
                return True
        except Exception:
            pass
        finally:
            if context is not None:
                try:
                    await context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    await browser.stop()
                except Exception:
                    pass
        _last_failure = time.monotonic()
        _save("sign_in_required")
        return False
