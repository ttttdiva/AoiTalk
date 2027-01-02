from __future__ import annotations

import difflib
import hashlib
import json
import os
import stat
import uuid
from pathlib import Path, PurePosixPath

from src.runtime_paths import SOURCE_ROOT
from .app_storage import is_credential_app_path
from .pinned_storage import pinned_parent, _windows_handle
from .storage_roots import StorageRoot, relative_parts
from .storage_io import StorageError
from contextlib import contextmanager


class StandardError(ValueError):
    pass


_LIMIT = 256 * 1024
_TEMPLATE = SOURCE_ROOT / 'resources' / 'app-repository-standard'
_ITEMS = ('aoitalk-repo.json', 'README.md', 'AGENTS.md', '.gitignore')


def _diff(name: str, old: bytes | None, new: bytes) -> str:
    before = (old or b'').decode('utf-8').splitlines(keepends=True)
    after = new.decode('utf-8').splitlines(keepends=True)
    chunks = difflib.unified_diff(before, after, fromfile='a/' + name, tofile='b/' + name)
    return ''.join(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n' for line in chunks)


def _hash(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


class RepositoryStandard:
    """Read-only inspection and explicit, independently reported standard changes."""

    def __init__(self, root: Path):
        self.root = Path(root).absolute()
        self._check(self.root)
        self.storage = StorageRoot('repository', 'repository', str(self.root), external=False)
        if not self.root.is_dir():
            raise StandardError('repository root is not a directory')

    def _check(self, path: Path) -> None:
        try:
            path.relative_to(self.root)
        except ValueError as exc:
            raise StandardError('outside repository') from exc
        current = self.root
        parts = path.relative_to(self.root).parts
        for part in ('', *parts):
            if part:
                if current.is_dir():
                    names = os.listdir(current)
                    if part not in names and any(n.casefold() == part.casefold() for n in names):
                        raise StandardError('path case does not match')
                current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise StandardError('link or reparse point is forbidden')

    def _path(self, name: str) -> Path:
        if not isinstance(name, str) or '\\' in name or ':' in name:
            raise StandardError('invalid path')
        p = PurePosixPath(name)
        if p.is_absolute() or any(x in ('.', '..') for x in name.split('/')):
            raise StandardError('invalid path')
        target = self.root.joinpath(*p.parts)
        self._check(target)
        return target

    @contextmanager
    def _open(self, name: str, flags: int = os.O_RDONLY):
        self._path(name)
        try:
            with pinned_parent(self.storage, name, write=bool(flags & (os.O_WRONLY | os.O_RDWR))) as (parent_fd, parent, leaf):
                entries = os.listdir(parent_fd if parent_fd is not None else parent)
                if leaf not in entries and any(entry.casefold() == leaf.casefold() for entry in entries):
                    raise StandardError('path case does not match')
                if os.name == 'nt':
                    import msvcrt
                    handle, close = _windows_handle(parent / leaf, flags=flags)
                    try:
                        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDWR if flags & os.O_RDWR else os.O_WRONLY if flags & os.O_WRONLY else os.O_RDONLY))
                    except BaseException:
                        close(handle)
                        raise
                else:
                    fd = os.open(leaf, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent_fd)
                with os.fdopen(fd, 'r+b' if flags & os.O_RDWR else 'wb' if flags & os.O_WRONLY else 'rb') as f:
                    info = os.fstat(f.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise StandardError('unsafe file')
                    yield f
        except (OSError, StorageError) as exc:
            raise StandardError('file unavailable or unsafe') from exc

    def _read(self, name: str, *, limit: int = _LIMIT) -> bytes:
        with self._open(name) as f:
            data = f.read(limit + 1)
        try:
            if len(data) > limit or b'\0' in data:
                raise StandardError('file is not bounded text')
            data.decode('utf-8')
            return data
        except UnicodeError as exc:
            raise StandardError('file cannot be read as UTF-8') from exc

    def read_document(self, name: str) -> str:
        parts = name.split('/')
        if is_credential_app_path(name) or not (name in ('README.md', 'AGENTS.md') or
                (len(parts) >= 2 and parts[0] == 'docs' and name.lower().endswith('.md')) or
                (len(parts) >= 2 and parts[-1] == 'AGENTS.md')):
            raise StandardError('document is not permitted')
        return self._read(name).decode('utf-8')

    def _list(self, directory: str, *, documents: bool) -> list[str]:
        result = []
        def walk(folder: str, depth: int):
            if depth > 8 or len(result) >= 1000:
                return
            try:
                with pinned_parent(self.storage, (folder + '/' if folder else '') + 'probe') as (fd, parent, _):
                    entries = list(os.scandir(fd if fd is not None else parent))
                    if len(entries) > 1000:
                        raise StandardError('directory is too large')
                    for entry in entries:
                        name = (folder + '/' if folder else '') + entry.name
                        if is_credential_app_path(name) or entry.is_symlink():
                            continue
                        try:
                            info = entry.stat(follow_symlinks=False)
                            if getattr(info, 'st_file_attributes', 0) & 0x400:
                                continue
                            if documents and stat.S_ISDIR(info.st_mode) and not entry.name.startswith('.') and entry.name.casefold() not in {'node_modules', 'venv', 'temp', 'cache', 'logs', 'data', 'workspaces', 'artifacts', '__pycache__'}:
                                walk(name, depth + 1)
                            elif stat.S_ISREG(info.st_mode):
                                if documents and (name.lower().endswith('.md') if name.startswith('docs/') else entry.name == 'AGENTS.md'):
                                    self.read_document(name)
                                    result.append(name)
                                elif not documents and entry.name.lower().endswith('.log'):
                                    self.read_log(entry.name)
                                    result.append(entry.name)
                        except (OSError, StandardError):
                            continue
            except FileNotFoundError:
                return
            except StorageError as exc:
                raise StandardError('directory unavailable or unsafe') from exc
        walk(directory, 0)
        return sorted(set(result))

    def list_documents(self) -> list[str]:
        result = self._list('', documents=True)
        for name in ('README.md', 'AGENTS.md'):
            try:
                self.read_document(name)
                result.append(name)
            except StandardError:
                pass
        return sorted(set(result))

    def list_logs(self) -> list[str]:
        directory = self._log_directory()
        return self._list(directory, documents=False) if directory else []

    def read_config(self) -> dict:
        if not self._path('aoitalk-repo.json').exists():
            return {'version': 1, 'commands': {'setup': '', 'start': '', 'verify': ''}, 'logs': '', 'integration_branch': '', 'shared_resources': [], 'app_manifest': 'aoitalk.app.yaml'}
        try:
            config = json.loads(self._read('aoitalk-repo.json'))
        except (ValueError, TypeError) as exc:
            raise StandardError('invalid configuration') from exc
        if not isinstance(config, dict) or config.get('version') != 1:
            raise StandardError('unsupported configuration')
        # Return only known, bounded display fields. Never resolve paths or execute commands.
        commands = config.get('commands', {})
        resources = config.get('shared_resources', [])
        if not isinstance(commands, dict) or not isinstance(resources, list) or len(resources) > 32:
            raise StandardError('invalid configuration')
        def value(v):
            if not isinstance(v, str) or len(v) > 2000 or any(ord(c) < 32 for c in v):
                raise StandardError('invalid configuration value')
            return v
        return {'version': 1, 'commands': {k: value(commands.get(k, '')) for k in ('setup', 'start', 'verify')},
                'logs': value(config.get('logs', '')), 'integration_branch': value(config.get('integration_branch', '')),
                'app_manifest': 'aoitalk.app.yaml', 'shared_resources': [{'path': value(r.get('path', '')), 'use': value(r.get('use', ''))}
                                     for r in resources if isinstance(r, dict)]}

    def _log_directory(self) -> str:
        directory = self.read_config().get('logs', '').rstrip('/')
        if not directory:
            return ''
        try:
            relative_parts(directory)
        except StorageError as exc:
            raise StandardError('invalid log directory') from exc
        if is_credential_app_path(directory):
            raise StandardError('invalid log directory')
        return directory

    def read_log(self, name: str, *, lines: int = 100) -> str:
        if not isinstance(lines, int) or isinstance(lines, bool) or not 1 <= lines <= 1000:
            raise StandardError('invalid line limit')
        if '/' in name or '\\' in name or not name.lower().endswith('.log') or is_credential_app_path(name):
            raise StandardError('invalid log name')
        directory = self._log_directory()
        if not directory:
            raise StandardError('log directory is not configured')
        with self._open(directory + '/' + name) as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - _LIMIT))
            data = f.read(_LIMIT)
        if size > _LIMIT:
            # The first bytes may start inside a UTF-8 character or a line.
            data = data.partition(b'\n')[2]
        try:
            if b'\0' in data:
                raise StandardError('log is not text')
            return ''.join(data.decode('utf-8').splitlines(keepends=True)[-lines:])
        except UnicodeError as exc:
            raise StandardError('log cannot be read as UTF-8') from exc

    def _proposal(self, name: str, old: bytes | None) -> bytes | None:
        if name == '.gitignore':
            if old is None:
                return b'temp/\n'
            if any(line.strip() in (b'temp/', b'/temp/') for line in old.splitlines()):
                return None
            return old + (b'\n' if old and not old.endswith(b'\n') else b'') + b'temp/\n'
        if old is not None:
            return None
        return (_TEMPLATE / name).read_bytes()

    def preview(self) -> dict:
        result = {}
        for name in _ITEMS:
            path = self._path(name)
            old = self._read(name) if path.exists() else None
            new = self._proposal(name, old)
            if new is None:
                continue
            diff = _diff(name, old, new)
            result[name] = {'expected_hash': _hash(old), 'diff': diff}
        return result

    @staticmethod
    def _write_stage(f, data: bytes) -> None:
        if f.write(data) != len(data):
            raise StandardError('incomplete write')
        f.flush()

    @staticmethod
    def _verify_windows_publication(kernel, handle, fd, destination: str) -> None:
        import ctypes
        from ctypes import wintypes

        final_path = kernel.GetFinalPathNameByHandleW
        final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        final_path.restype = wintypes.DWORD
        size = final_path(handle, None, 0, 0)
        if not size:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_unicode_buffer(size + 1)
        length = final_path(handle, buffer, len(buffer), 0)
        if not length or length >= len(buffer):
            raise StandardError('cannot verify published path')
        actual = buffer.value
        if actual.startswith('\\\\?\\UNC\\'):
            actual = '\\\\' + actual[8:]
        elif actual.startswith('\\\\?\\'):
            actual = actual[4:]
        if os.path.normcase(os.path.realpath(actual)) != os.path.normcase(os.path.realpath(destination)):
            raise StandardError('published path mismatch')
        staged = os.fstat(fd)
        target = os.stat(destination, follow_symlinks=False)
        if (staged.st_dev, staged.st_ino) != (target.st_dev, target.st_ino) or not stat.S_ISREG(target.st_mode):
            raise StandardError('published file mismatch')

    def _create_complete(self, name: str, data: bytes) -> None:
        if os.name != 'nt':
            import ctypes
            import errno

            with pinned_parent(self.storage, name, write=True) as (parent_fd, _, leaf):
                descriptor = None
                try:
                    descriptor = os.open('.', os.O_TMPFILE | os.O_WRONLY, 0o600, dir_fd=parent_fd)
                except (AttributeError, OSError):
                    pass
                if descriptor is not None:
                    with os.fdopen(descriptor, 'wb') as f:
                        info = os.fstat(f.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 0:
                            raise StandardError('unsafe file')
                        self._write_stage(f, data)
                        libc = ctypes.CDLL(None, use_errno=True)
                        linkat = libc.linkat
                        linkat.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
                        linkat.restype = ctypes.c_int
                        if linkat(f.fileno(), b'', parent_fd, os.fsencode(leaf), 0x1000) == 0:
                            return
                        error = ctypes.get_errno()
                        if error not in (errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL, errno.EPERM, errno.ENOENT):
                            raise OSError(error, os.strerror(error))
                # A private directory on the destination volume keeps the named
                # stage inaccessible until a no-replace hard link publishes it.
                staging = '.aoitalk-standard-' + uuid.uuid4().hex
                os.mkdir(staging, 0o700, dir_fd=parent_fd)
                stage_fd = None
                try:
                    stage_fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
                    descriptor = os.open('file', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=stage_fd)
                    with os.fdopen(descriptor, 'wb') as f:
                        self._write_stage(f, data)
                    try:
                        os.link('file', leaf, src_dir_fd=stage_fd, dst_dir_fd=parent_fd, follow_symlinks=False)
                    except OSError as exc:
                        raise StandardError(f'complete file publication unavailable: {exc}') from exc
                finally:
                    if stage_fd is not None:
                        try:
                            os.unlink('file', dir_fd=stage_fd)
                        except FileNotFoundError:
                            pass
                        os.close(stage_fd)
                    os.rmdir(staging, dir_fd=parent_fd)
            return

        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create.restype = wintypes.HANDLE
        set_info = kernel.SetFileInformationByHandle
        set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        set_info.restype = wintypes.BOOL
        close = kernel.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        staging = '.aoitalk-standard-' + uuid.uuid4().hex
        with pinned_parent(self.storage, name, write=True) as (_, parent, leaf):
            handle = create(str(parent / staging), 0x40000000 | 0x10000, 1, None, 1, 0x00200000, None)
            if handle == wintypes.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            published = False
            fd = None
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_WRONLY)
                with os.fdopen(fd, 'wb', closefd=False) as f:
                    self._write_stage(f, data)
                destination = str(parent / leaf).encode('utf-16-le')
                class RenameInfo(ctypes.Structure):
                    _fields_ = [('replace', wintypes.BOOL), ('root', wintypes.HANDLE), ('length', wintypes.DWORD), ('filename', ctypes.c_wchar * (len(destination) // 2 + 1))]
                info = RenameInfo()
                info.replace = False
                info.root = None
                info.length = len(destination)
                ctypes.memmove(ctypes.addressof(info) + RenameInfo.filename.offset, destination, len(destination))
                if not set_info(handle, 3, ctypes.byref(info), ctypes.sizeof(info)):
                    raise ctypes.WinError(ctypes.get_last_error())
                self._verify_windows_publication(kernel, handle, fd, str(parent / leaf))
                published = True
            finally:
                try:
                    if not published:
                        disposition = wintypes.BOOL(True)
                        if not set_info(handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)):
                            raise ctypes.WinError(ctypes.get_last_error())
                finally:
                    if fd is None:
                        close(handle)
                    else:
                        os.close(fd)

    def apply(self, preview: dict, selected: list[str]) -> dict:
        applied, failed = [], {}
        for name in dict.fromkeys(selected):
            try:
                if name not in _ITEMS or name not in preview:
                    raise StandardError('item was not previewed')
                path = self._path(name)
                old = self._read(name) if path.exists() else None
                new = self._proposal(name, old)
                if _hash(old) != preview[name].get('expected_hash') or new is None:
                    raise StandardError('preview conflict')
                actual = _diff(name, old, new)
                if actual != preview[name].get('diff'):
                    raise StandardError('preview mismatch')
                if old is None:
                    self._create_complete(name, new)
                else:
                    with self._open(name, os.O_RDWR | os.O_APPEND) as f:
                        if os.name == 'nt':
                            import msvcrt
                            f.seek(0)
                            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, max(1, _LIMIT + 1))
                        else:
                            import fcntl
                            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                        try:
                            f.seek(0)
                            current = f.read(_LIMIT + 1)
                            if current != old or _hash(current) != preview[name].get('expected_hash'):
                                raise StandardError('preview conflict')
                            f.write(new[len(old):])
                            f.flush()
                        finally:
                            if os.name == 'nt':
                                f.seek(0)
                                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, max(1, _LIMIT + 1))
                            else:
                                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                applied.append(name)
            except (OSError, StandardError, ValueError, TypeError) as exc:
                failed[str(name)] = str(exc)
        return {'applied': applied, 'failed': failed}
