"""Per-user startup gate for the existing AoiTalk scheduled task (Windows).

The scheduled-task entrypoint delegates here; this repository is the source
of truth. Saved original-action.json and the lifetime guard remain in
%LOCALAPPDATA%/AoiTalk/startup-recovery/.
"""
import ctypes, json, msvcrt, os, socket, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path
import psutil

HERE = Path(os.environ['LOCALAPPDATA']) / 'AoiTalk' / 'startup-recovery'
ROOT = Path(r'C:\AoiTalk')
BASE_PYTHON = Path(getattr(sys, '_base_executable', sys.executable))
DEADLINE = 60.0
LOCK_DEADLINE = 15.0

class GateError(Exception): pass
class NotReady(GateError): pass

def path_equal(a, b):
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))

def coordinator_identity(p):
    args = p.cmdline()
    return (path_equal(p.exe(), BASE_PYTHON) and len(args) == 5
            and path_equal(args[0], BASE_PYTHON)
            and args[1:] == ['-m', 'src.shared_local_runtime', '--serve', '--direct-python']
            and path_equal(p.cwd(), ROOT))

def listeners(port):
    # Enumerate all local listeners, including IPv6 wildcard; fail closed on uncertainty.
    result = {}
    for c in psutil.net_connections(kind='tcp'):
        if c.status == psutil.CONN_LISTEN and c.laddr.port == port:
            if c.pid is None: raise GateError(f'port {port}: listener owner unavailable')
            p = psutil.Process(c.pid)
            result[p.pid] = p
    return list(result.values())

def matching_coordinator():
    found = []
    for p in psutil.process_iter(['name']):
        if (p.info.get('name') or '').lower() in ('python.exe', 'pythonw.exe'):
            try:
                if coordinator_identity(p): found.append(p)
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
    return found

def health(port, path):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=2) as response:
        if response.status != 200: raise GateError(f'port {port}: unexpected HTTP status')
        return json.load(response)

def verify(port, identity, path, check):
    owners = listeners(port)
    if not owners: return False
    try:
        if len(owners) != 1 or not identity(owners[0]):
            raise GateError(f'port {port}: unexpected listener identity; no process was stopped')
        pid, created = owners[0].pid, owners[0].create_time()
        try:
            body = health(port, path)
        except urllib.error.HTTPError as e:
            raise GateError(f'port {port}: unexpected HTTP status {e.code}') from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            after = listeners(port)
            if len(after) != 1 or after[0].pid != pid or after[0].create_time() != created or not identity(after[0]):
                raise GateError(f'port {port}: listener changed during verification') from e
            raise NotReady(f'port {port}: owned service is not responding yet') from e
        except (ValueError, TypeError) as e:
            raise GateError(f'port {port}: invalid service response') from e
        if not check(body): raise GateError(f'port {port}: unexpected service response')
        after = listeners(port)
        if len(after) != 1 or after[0].pid != pid or after[0].create_time() != created or not identity(after[0]):
            raise GateError(f'port {port}: listener changed during verification')
        return True
    except (psutil.Error, OSError) as e:
        raise GateError(f'port {port}: cannot verify listener or service: {type(e).__name__}') from e

def available(port):
    try:
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s.bind(('0.0.0.0', port))
    except OSError as e:
        raise GateError(f'port {port}: cannot bind ({e.winerror or e.errno}); WSL reservation or another owner may block it; stop and coordinate recovery') from e

def wait_ready(port, identity, path, check, until):
    observed = None
    while time.monotonic() < until:
        owners = listeners(port)
        if owners:
            if len(owners) != 1 or not identity(owners[0]):
                raise GateError(f'port {port}: unexpected listener identity')
            current = (owners[0].pid, owners[0].create_time())
            if observed is not None and current != observed:
                raise GateError(f'port {port}: listener changed while waiting')
            observed = current
        elif observed is not None:
            raise GateError(f'port {port}: listener disappeared while waiting')
        try:
            if verify(port, identity, path, check): return
        except NotReady:
            pass
        time.sleep(0.25)
    raise GateError(f'port {port}: readiness timed out; inspect the existing process and coordinate recovery')

def startup_source():
    # The logon gate can also be called through a registered entry point.
    sys.path.insert(0, str(ROOT / "scripts"))
    from runtime_snapshot import selected_source
    return selected_source(ROOT)

def prepare(preflight=False):
    cv = lambda d: isinstance(d, dict) and d.get('service') == 'aoitalk-shared-local-runtime' and d.get('protocol_version') == 1 and bool(d.get('broker_id'))
    def initially_ready(port, identity, path, check):
        try:
            return verify(port, identity, path, check)
        except NotReady:
            if preflight: raise
            return False
    if not initially_ready(47641, coordinator_identity, '/v1/capabilities', cv):
        if preflight: raise GateError('preflight: coordinator is not ready; no process started')
        coordinators = matching_coordinator()
        if len(coordinators) > 1: raise GateError('multiple coordinator processes; resolve manually')
        if not coordinators:
            available(47641)
            sys.path.insert(0, str(startup_source()))
            from src.shared_local_runtime.launcher import launch_coordinator
            launch_coordinator()
        wait_ready(47641, coordinator_identity, '/v1/capabilities', cv, time.monotonic() + DEADLINE)
    # Recheck the coordinator before invoking the original action.
    if not verify(47641, coordinator_identity, '/v1/capabilities', cv):
        raise GateError('service disappeared during preflight; original action was not started')

class Guard:
    def __enter__(self):
        self.f = open(HERE / 'startup.lock', 'a+b')
        self.f.seek(0); self.f.write(b'0'); self.f.flush()
        until = time.monotonic() + LOCK_DEADLINE
        while True:
            try:
                self.f.seek(0); msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1); return self
            except OSError:
                if time.monotonic() >= until:
                    self.f.close(); raise GateError('startup guard busy; another invocation is running')
                time.sleep(.25)
    def __exit__(self, *_):
        self.f.seek(0); msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1); self.f.close()

def run_original():
    with (HERE / 'original-action.json').open(encoding='utf-8-sig') as f: action = json.load(f)
    if not (action['Execute'].lower() == 'cmd.exe' and action['Arguments'] == '/c "C:\\AoiTalk\\run.bat"' and path_equal(action['WorkingDirectory'], ROOT)):
        raise GateError('saved original action differs from expected; refusing to launch')
    return subprocess.call('"' + action['Execute'] + '" ' + action['Arguments'], cwd=action['WorkingDirectory'])

def main(argv):
    if argv not in ([], ['--preflight'], ['--prepare-only']): raise GateError('invalid arguments')
    if argv == ['--prepare-only']:
        prepare(preflight=False)
        print('Shared local runtime ready', flush=True)
        return 0
    # Read-only preflight never acquires or mutates the lifetime guard.
    if argv:
        prepare(preflight=True)
        print('Preflight OK: coordinator identity and API response verified')
        return 0
    # The old protected task may remain a short-lived logon entrypoint.
    # The per-user supervisor task owns the persistent application lifecycle.
    config_path = HERE.parent / "supervisor" / "settings.json"
    if config_path.is_file():
        sys.path.insert(0, str(startup_source() / "scripts"))
        from windows_supervisor import request_backend
        return request_backend()
    # Normal invocations stay serialized for the lifetime of the original action.
    ctypes.windll.kernel32.SetConsoleTitleW("41_AoiTalk - startup gate")
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] AoiTalk: checking shared local runtime before startup", flush=True)
    with Guard():
        prepare(preflight=False)
        print("AoiTalk: shared local runtime ready; launching backend", flush=True)
        return run_original()

if __name__ == '__main__':
    try: sys.exit(main(sys.argv[1:]))
    except Exception as e:
        message = f'{time.strftime("%Y-%m-%d %H:%M:%S")} startup gate failed: {type(e).__name__}: {e}'
        if sys.argv[1:] != ['--preflight']:
            try:
                with (HERE / 'startup-failure.log').open('a', encoding='utf-8') as log: log.write(message + '\n')
            except OSError: pass
        print(message, file=sys.stderr)
        sys.exit(1)
