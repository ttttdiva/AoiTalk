"""Normal Edge only during Dola sign-in. Attach only after stable signed-in UI."""
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit

import psutil

from src.services.dola_transport import CHAT


def browsers(directory, *, owned_pid=None):
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").lower() != "msedge.exe":
            continue
        try:
            args = proc.cmdline()
            if any(arg.startswith("--type=") for arg in args):
                continue
            if any(arg.startswith("--user-data-dir=") and
                   Path(arg.partition("=")[2].strip('"')).resolve() == directory for arg in args):
                if (owned_pid and proc.pid == owned_pid and "--remote-debugging-port=0" in args
                        and "--remote-debugging-address=127.0.0.1" in args
                        and "--profile-directory=Default" in args):
                    yield proc
                    continue
                if any(arg.startswith(("--remote-debugging", "--headless", "--enable-automation"))
                       for arg in args):
                    raise ValueError("Profile in use by an automated session")
                yield proc
        except psutil.NoSuchProcess:
            continue


def installed_edge():
    for key in ("ProgramFiles(x86)", "ProgramFiles"):
        if os.environ.get(key):
            path = Path(os.environ[key]) / "Microsoft/Edge/Application/msedge.exe"
            if path.is_file():
                return path
    raise ValueError("Edge unavailable")


def signed_in(labels):
    # Neither an anonymous reply nor a model selector proves account ownership.
    if any(re.search(r"ログイン|続ける|確認が必要|同意|sign in|log in|continue with|verify|consent",
                     label, re.I) for label in labels):
        return False
    # The signed-in sidebar also exists on the default Work landing page.
    return ({"設定", "チャットリスト設定", "新規プロジェクト", "チャット", "ワーク"} <= labels
            and any(item.startswith("新しいチャット ctrl ") for item in labels)
            or {"settings", "chat list settings", "new project", "chat", "work"} <= labels
            and any(item.startswith("new chat ctrl ") for item in labels))


def windows(pid):
    import win32gui
    import win32process

    handles = []

    def collect(hwnd, _):
        if win32process.GetWindowThreadProcessId(hwnd)[1] == pid and win32gui.IsWindowVisible(hwnd):
            handles.append(hwnd)
    win32gui.EnumWindows(collect, None)
    return handles


def confirmed_window(proc):
    """Inspect only the dedicated Dola window. Never traverse an identity page."""
    import win32gui

    handles = windows(proc.pid)
    if len(handles) != 1:
        return None
    hwnd = handles[0]
    if (win32gui.GetClassName(hwnd) != "Chrome_WidgetWin_1"
            or not win32gui.GetWindowText(hwnd).startswith("Dola")
            or not win32gui.IsWindowEnabled(hwnd)):
        return None
    from pywinauto import Desktop

    window = Desktop(backend="uia").window(handle=hwnd).wrapper_object()
    if len(window.descendants(control_type="TabItem")) != 1:
        return None
    docs = [d for d in window.descendants(control_type="Document") if d.is_visible()]
    if len(docs) != 1 or not docs[0].window_text().startswith("Dola"):
        return None
    doc = docs[0]
    url = urlsplit(doc.iface_value.CurrentValue)
    if (url.scheme, url.netloc, url.path) != ("https", "www.dola.com", "/chat/"):
        return None
    if url.fragment or window.descendants(control_type="Window"):
        return None
    labels = {b.window_text().strip().casefold() for b in doc.descendants(control_type="Button")
              if b.is_visible()}
    if not signed_in(labels) or not proc.is_running() or windows(proc.pid) != [hwnd]:
        return None
    return hwnd


def await_chat(proc, report):
    previous = None
    missing = 0
    while proc.is_running():
        missing = 0 if windows(proc.pid) else missing + 1
        if missing >= 4:
            raise ValueError("Dedicated Edge has no window")
        try:
            hwnd = confirmed_window(proc)
        except Exception:
            hwnd = None
        if hwnd and hwnd == previous:
            return hwnd
        previous = hwnd
        report("confirming_chat" if hwnd else "waiting_identity")
        time.sleep(3)
    raise ValueError("Dedicated Edge exited")


def launch(directory):
    if os.name != "nt" or list(browsers(directory)):
        raise ValueError("Dedicated profile unavailable")
    exe = installed_edge()
    child = subprocess.Popen(
        [str(exe), f"--user-data-dir={directory}", "--profile-directory=Default", "--no-first-run",
         "--disable-background-mode", "--remote-debugging-address=127.0.0.1",
         "--remote-debugging-port=0", "--new-window", CHAT],
        creationflags=subprocess.CREATE_NO_WINDOW)
    return psutil.Process(child.pid)


def native_login(directory, report):
    proc = launch(directory)
    started = proc.create_time()
    try:
        hwnd = await_chat(proc, report)
    except Exception:
        reap_background(directory, (proc.pid, started, None))
        raise
    return proc.pid, started, hwnd


def endpoint(directory, identity):
    pid, started, hwnd = identity
    found = list(browsers(directory, owned_pid=pid))
    if (len(found) != 1 or found[0].pid != pid or found[0].create_time() != started
            or Path(found[0].exe()) != installed_edge() or confirmed_window(found[0]) != hwnd):
        raise ValueError("Dedicated Edge changed")
    ports = [c.laddr.port for c in found[0].net_connections(kind="tcp4")
             if c.status == psutil.CONN_LISTEN and c.laddr.ip == "127.0.0.1"]
    if len(ports) != 1:
        raise ValueError("Ambiguous local Edge endpoint")
    return f"http://127.0.0.1:{ports[0]}"

def reap_background(directory, identity):
    """Only the browser launched by this watch, after its last window disappears."""
    pid, started, _ = identity
    try:
        proc = psutil.Process(pid)
        if proc.create_time() != started:
            return
        try:
            proc.wait(timeout=8)
            return
        except psutil.TimeoutExpired:
            pass
        if (list(browsers(directory, owned_pid=pid)) == [proc]
                and Path(proc.exe()) == installed_edge() and proc.is_running() and not windows(pid)):
            proc.terminate()
            proc.wait(timeout=5)
    except psutil.NoSuchProcess:
        pass
