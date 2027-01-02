"""Observe and optionally start the Grok Bot desktop application."""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import psutil
from filelock import FileLock, Timeout

from src.runtime_paths import HOME_ROOT
from src.services.agent_link.grok_native.profile import WindowsProfileReader
from src.services.grok_bot_chat_service import _read_section

START_TIMEOUT_SECONDS = 60.0
POLL_SECONDS = 0.5
LAUNCH_COOLDOWN_SECONDS = 300.0
MINIMIZE_WATCH_SECONDS = 5.0
_THREAD_LOCK = threading.Lock()
_last_launch_failure: float | None = None
_SIGNED_OUT = 'Grok Bot のデスクトップアプリがサインインしていません。アプリでサインインしてから、もう一度送ってください。送信はしていません。'


@dataclass(frozen=True)
class GrokBotDesktopObservation:
    platform_supported: bool
    running: bool
    ready: bool
    signed_in: bool | None
    autostart: bool
    executable: Path | None

    @property
    def launchable(self) -> bool:
        return self.platform_supported and self.autostart and self.executable is not None


@dataclass(frozen=True)
class GrokBotDesktopState:
    ready: bool
    code: str
    message: str
    launched: bool = False


def _resolve_executable(section: Mapping) -> Path | None:
    configured = section.get('desktop_executable')
    if isinstance(configured, str):
        path = Path(configured)
        if path.is_absolute() and path.is_file():
            return path
    local = os.environ.get('LOCALAPPDATA')
    if local:
        path = Path(local) / 'Programs' / 'Grok Bot' / 'Grok Bot.exe'
        if path.is_file():
            return path
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall') as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                        name = winreg.QueryValueEx(key, 'DisplayName')[0]
                        if not isinstance(name, str) or not name.startswith('Grok Bot'):
                            continue
                        command = winreg.QueryValueEx(key, 'UninstallString')[0].strip()
                        match = re.match(r'^"([^"]+\.exe)"|^(.+?\.exe)(?:\s|$)', command, re.IGNORECASE)
                        if match:
                            path = Path(match.group(1) or match.group(2)).parent / 'Grok Bot.exe'
                            if path.is_file():
                                return path
                except Exception:
                    continue
    except Exception:
        pass
    return None


def _list_processes() -> list[tuple[int, str, float]]:
    result = []
    for process in psutil.process_iter(['pid', 'name', 'create_time']):
        try:
            info = process.info
            name = info['name']
            if name and name.casefold().removesuffix('.exe') == 'grok bot':
                result.append((info['pid'], name, info['create_time']))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return result


def _read_status() -> Mapping | None:
    try:
        value = json.loads(WindowsProfileReader().read('desktop-status.json'))
        return value if isinstance(value, dict) else None
    except Exception:
        return None


def _status_matches(status: Any, processes: list[tuple[int, str, float]]) -> bool:
    if not isinstance(status, Mapping) or type(status.get('pid')) is not int:
        return False
    try:
        return any(pid == status['pid'] and abs(created * 1000 - status['startedAtMs']) <= 10000 for pid, _, created in processes)
    except (TypeError, KeyError, ValueError):
        return False


def _popen_detached(executable: Path, popen=subprocess.Popen) -> int:
    env = os.environ.copy()
    for key in ('ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'ELECTRON_ENABLE_LOGGING'):
        env.pop(key, None)
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 7
    kwargs = dict(cwd=executable.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True, shell=False, env=env,
                  startupinfo=startupinfo, creationflags=0x01000208)
    try:
        return popen([str(executable)], **kwargs).pid
    except OSError:
        kwargs['creationflags'] = 0x208
        return popen([str(executable)], **kwargs).pid


def _spawn(executable: Path) -> int:
    return _popen_detached(executable)


def _minimize_windows(root_pid: int) -> int:
    try:
        pids = {root_pid}
        try:
            pids.update(child.pid for child in psutil.Process(root_pid).children(recursive=True))
        except Exception:
            pass
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        count = 0
        @callback_type
        def visit(hwnd, _):
            nonlocal count
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 7)
                count += 1
            return True
        user32.EnumWindows(visit, 0)
        return count
    except Exception:
        return 0


def _now() -> float:
    return time.monotonic()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _lock_path() -> Path:
    root = Path(os.environ.get('AOITALK_DATA_DIR') or HOME_ROOT / 'data')
    if not root.is_absolute():
        root = HOME_ROOT / root
    path = root.resolve() / 'grok_bot_chat' / 'desktop-launch.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def observe_grok_bot_desktop(config: Any) -> GrokBotDesktopObservation:
    section = _read_section(config)
    if not isinstance(section, Mapping):
        section = {}
    autostart = section.get('desktop_autostart') is not False
    if sys.platform != 'win32':
        return GrokBotDesktopObservation(False, False, False, None, autostart, None)
    processes = _list_processes()
    status = _read_status()
    matches = bool(processes) and _status_matches(status, processes)
    signed_in = status.get('signedIn') is True if matches else None
    return GrokBotDesktopObservation(True, bool(processes), matches and signed_in is True, signed_in, autostart, _resolve_executable(section))


def _minimize_watch(root_pid: int) -> None:
    deadline = _now() + MINIMIZE_WATCH_SECONDS
    while _now() < deadline:
        try:
            _minimize_windows(root_pid)
        except Exception:
            pass
        _sleep(POLL_SECONDS)


def _timeout_message(obs: GrokBotDesktopObservation) -> str:
    exe = str(obs.executable) if obs.executable is not None else 'スタートメニューの「Grok Bot」'
    return f'Grok Bot のデスクトップアプリが 60 秒以内に使える状態になりませんでした。アプリの画面を確かめてください: {exe}。送信はしていません。'


def ensure_grok_bot_desktop(config: Any) -> GrokBotDesktopState:
    global _last_launch_failure
    obs = observe_grok_bot_desktop(config)
    if not obs.platform_supported:
        return GrokBotDesktopState(True, 'not_applicable', '')
    if obs.ready:
        return GrokBotDesktopState(True, 'ready', '')
    if obs.running and obs.signed_in is False:
        return GrokBotDesktopState(False, 'signed_out', _SIGNED_OUT)
    with _THREAD_LOCK:
        try:
            with FileLock(str(_lock_path()), timeout=START_TIMEOUT_SECONDS + 15):
                obs = observe_grok_bot_desktop(config)
                if obs.ready:
                    return GrokBotDesktopState(True, 'ready', '')
                launched = False
                root_pid = None
                if not obs.running:
                    exe = str(obs.executable) if obs.executable is not None else 'スタートメニューの「Grok Bot」'
                    if not obs.autostart:
                        return GrokBotDesktopState(False, 'autostart_disabled', f'Grok Bot のデスクトップアプリが起動していません（自動起動は設定で無効です）。手で起動してください: {exe}。送信はしていません。')
                    if obs.executable is None:
                        return GrokBotDesktopState(False, 'executable_not_found', 'Grok Bot のデスクトップアプリが見つかりません。インストールするか、設定 grok_bot_chat.desktop_executable に Grok Bot.exe の場所を入れてください。送信はしていません。')
                    if _last_launch_failure is not None and _now() - _last_launch_failure < LAUNCH_COOLDOWN_SECONDS:
                        return GrokBotDesktopState(False, 'launch_cooldown', f'直前に Grok Bot のデスクトップアプリの自動起動が失敗したため、5 分間は起動し直しません。手で起動してください: {exe}。送信はしていません。')
                    try:
                        root_pid = _spawn(obs.executable)
                    except Exception:
                        _last_launch_failure = _now()
                        return GrokBotDesktopState(False, 'launch_failed', f'Grok Bot のデスクトップアプリを起動できませんでした。手で起動してください: {exe}（スタートメニューの「Grok Bot」）。送信はしていません。')
                    launched = True
                deadline = _now() + START_TIMEOUT_SECONDS
                while _now() < deadline:
                    obs = observe_grok_bot_desktop(config)
                    if obs.ready:
                        if launched:
                            _minimize_watch(root_pid)
                        _last_launch_failure = None
                        return GrokBotDesktopState(True, 'launched' if launched else 'ready', '', launched=launched)
                    _sleep(POLL_SECONDS)
                if obs.signed_in is False:
                    return GrokBotDesktopState(False, 'signed_out', _SIGNED_OUT)
                if launched:
                    _last_launch_failure = _now()
                return GrokBotDesktopState(False, 'start_timeout', _timeout_message(obs))
        except Timeout:
            return GrokBotDesktopState(False, 'start_timeout', _timeout_message(obs))
