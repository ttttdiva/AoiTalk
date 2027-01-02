"""Linux subreaper-backed process ownership. Completion is an affirmative receipt."""

import ctypes
import hashlib
import hmac
import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import tempfile

import psutil


def _scope():
    with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
        return f.read().strip()


def _signed_receipt(identity, key):
    payload = {k: identity[k] for k in ("token", "boot", "pid", "create_time")}
    payload["assertion"] = "all_children_reaped"
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    return {
        **payload,
        "mac": hmac.new(bytes.fromhex(key), encoded, hashlib.sha256).hexdigest(),
    }


def observe(identity, key=None):
    try:
        if (
            identity.get("version") != 2
            or identity.get("kind") != "linux-subreaper"
            or identity.get("verified") is not True
            or identity["boot"] != _scope()
            or type(identity["pid"]) is not int
            or identity["pid"] <= 0
            or not isinstance(identity["create_time"], (float, int))
            or not isinstance(identity["token"], str)
            or len(identity["token"]) != 64
            or any(c not in "0123456789abcdef" for c in identity["token"])
        ):
            return None
        path = identity["receipt"]
        if not isinstance(path, str) or not os.path.isabs(path):
            return None
        try:
            with open(path, encoding="ascii") as f:
                receipt = json.load(f)
            if isinstance(key, str) and len(key) == 64:
                expected = _signed_receipt(identity, key)
                if (
                    isinstance(receipt, dict)
                    and set(receipt) == set(expected)
                    and all(receipt[k] == v for k, v in expected.items() if k != "mac")
                    and isinstance(receipt["mac"], str)
                    and hmac.compare_digest(receipt["mac"], expected["mac"])
                ):
                    return True
            return None
        except FileNotFoundError:
            pass
        try:
            process = psutil.Process(identity["pid"])
            if (
                abs(process.create_time() - identity["create_time"]) < 0.001
                and process.status() != psutil.STATUS_ZOMBIE
            ):
                return False
        except psutil.NoSuchProcess:
            pass
        return None
    except (KeyError, TypeError, ValueError, OSError, psutil.Error):
        return None


def cleanup(identity):
    """Remove only our exact regular receipt and its empty private directory."""
    try:
        token = identity["token"]
        path = identity["receipt"]
        directory = os.path.dirname(path)
        name = os.path.basename(directory)
        prefix = "aoitalk-owned-" + token + "-"
        if (
            len(token) != 64
            or any(c not in "0123456789abcdef" for c in token)
            or os.path.basename(path) != "complete.json"
            or os.path.dirname(directory) != tempfile.gettempdir()
            or not name.startswith(prefix)
            or len(name[len(prefix) :]) != 8
            or any(
                c not in "abcdefghijklmnopqrstuvwxyz0123456789_"
                for c in name[len(prefix) :]
            )
        ):
            return
        parent = os.open(tempfile.gettempdir(), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fd = os.open(
                name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
            try:
                info = os.fstat(fd)
                if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                    return
                for filename in ("complete.json", "complete.json.tmp"):
                    try:
                        entry = os.stat(filename, dir_fd=fd, follow_symlinks=False)
                        if (
                            not stat.S_ISREG(entry.st_mode)
                            or entry.st_uid != os.getuid()
                        ):
                            return
                        os.unlink(filename, dir_fd=fd)
                    except FileNotFoundError:
                        pass
            finally:
                os.close(fd)
            os.rmdir(name, dir_fd=parent)
        finally:
            os.close(parent)
    except (KeyError, TypeError, ValueError, OSError):
        return


class Tree:
    def __init__(self, process, identity):
        self.process, self.identity = process, identity

    def close(self):
        pass


class _SupervisorProcess(subprocess.Popen):
    def kill(self):
        # The subreaper must stay alive until every descendant has been waited for.
        self.send_signal(signal.SIGTERM)


async def spawn(argv, record, name, options):
    if name is not None:
        raise ValueError("Linux owned trees do not accept a job name")
    flags = options.pop("creationflags", 0)
    if flags:
        raise ValueError("Windows creation flags are unavailable")
    shell = options.pop("shell", False)
    if options.get("preexec_fn") is not None or options.get("pass_fds"):
        raise ValueError("unsupported process options")
    options.pop("preexec_fn", None)
    options.pop("pass_fds", None)
    token = secrets.token_hex(32)
    key = secrets.token_hex(32)
    directory = tempfile.mkdtemp(prefix="aoitalk-owned-" + token + "-")
    info = os.stat(directory, follow_symlinks=False)
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        os.rmdir(directory)
        raise OSError("private owned process directory unavailable")
    receipt = os.path.join(directory, "complete.json")
    control_r, control_w = os.pipe()
    ready_r, ready_w = os.pipe()
    proc = None
    recorded = False
    try:
        payload = json.dumps(
            {
                "argv": argv,
                "shell": shell,
                "receipt": receipt,
                "control": control_r,
                "ready": ready_w,
            },
            default=os.fspath,
        )
        proc = _SupervisorProcess(
            [sys.executable, os.path.abspath(__file__), payload],
            pass_fds=(control_r, ready_w),
            **options,
        )
        os.close(control_r)
        control_r = -1
        os.close(ready_w)
        ready_w = -1
        if os.read(ready_r, 1) != b"R":
            raise OSError("Linux subreaper failed to initialize")
        identity = {
            "version": 2,
            "kind": "linux-subreaper",
            "verified": True,
            "boot": _scope(),
            "pid": proc.pid,
            "create_time": psutil.Process(proc.pid).create_time(),
            "token": token,
            "receipt": receipt,
        }
        os.write(
            control_w,
            json.dumps({"identity": identity, "key": key}).encode("ascii") + b"\n",
        )
        private_record = getattr(record, "_record_private", None)
        if private_record is None:
            await record(identity)
        else:
            await private_record(identity, key)
        recorded = True
        os.write(control_w, b"G")
        os.close(control_w)
        control_w = -1
        return Tree(proc, identity)
    except BaseException:
        if control_w != -1:
            os.close(control_w)
            control_w = -1
        if proc is not None:
            proc.wait(timeout=5)
        if not recorded:
            cleanup({"token": token, "receipt": receipt})
        raise
    finally:
        for fd in (control_r, control_w, ready_r, ready_w):
            if fd != -1:
                os.close(fd)


def _supervise(config):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(4, 0, 0, 0, 0) != 0 or libc.prctl(36, 1, 0, 0, 0) != 0:
        return 125
    cancelled = [False]

    def cancel(signum, frame):
        cancelled[0] = True

    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    os.write(config["ready"], b"R")
    os.close(config["ready"])
    with os.fdopen(config["control"], "rb") as f:
        line = f.readline()
        go = f.read(1) if line else b""
    if not line:
        return 125
    private = json.loads(line)
    identity, key = private["identity"], private["key"]
    try:
        child = (
            None
            if cancelled[0] or go != b"G"
            else subprocess.Popen(config["argv"], shell=config["shell"])
        )
        status = -signal.SIGTERM if child is None else None
    except OSError as exc:
        print(f"owned process launch failed: {exc}", file=sys.stderr)
        child, status = None, 127
    while True:
        if cancelled[0]:
            # Repeated enumeration also catches descendants reparented to this subreaper.
            try:
                descendants = psutil.Process().children(recursive=True)
                for process in reversed(descendants):
                    try:
                        process.kill()
                    except psutil.NoSuchProcess:
                        pass
            except psutil.Error:
                pass
        try:
            pid, value = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if child is not None and pid == child.pid:
            status = os.waitstatus_to_exitcode(value)
        if not pid:
            import time

            time.sleep(0.03)
    receipt = _signed_receipt(identity, key)
    tmp = config["receipt"] + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        json.dump(receipt, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, config["receipt"])
    if status is not None and status < 0:
        sig = -status
        signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
    return status if status is not None else 125


if __name__ == "__main__":
    sys.exit(_supervise(json.loads(sys.argv[1])))
