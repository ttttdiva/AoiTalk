"""Owner-scoped repository registry. Transaction boundaries belong to callers."""
from __future__ import annotations
import asyncio
import os
import subprocess
from pathlib import Path
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from src.runtime_paths import HOME_ROOT
from src.memory.models.app_repositories import AppRepository, AppRepositoryParent
from src.memory.models.apps import App
from src.services.app_storage import get_app_workspace_path
from src.services.app_repository_git_settings import GIT_PATH_FLAGS, safe_git_settings


class RepositoryError(ValueError):
    pass


_IDENTITY_QUERY = ('rev-parse', '--show-toplevel', '--git-common-dir')


def _git(path, *args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0')
    try:
        # This path-only query never reads or compares file content. Keep
        # conversion settings for all other calls and isolate Git as usual.
        conversion = () if args == _IDENTITY_QUERY else safe_git_settings(path, env)
        return subprocess.run(['git', *GIT_PATH_FLAGS, '--no-optional-locks', *conversion, '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull, '-c', 'diff.external=', '-c', 'submodule.recurse=false', *args], cwd=path, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RepositoryError('Git を実行できません') from e


def _canonical(path):
    p = Path(path)
    if not p.is_absolute() or not p.is_dir():
        raise RepositoryError('存在する絶対ディレクトリを指定してください')
    return p.resolve()


def _git_identity(path: Path) -> tuple[Path, str]:
    result = _git(path, *_IDENTITY_QUERY)
    # Git reports one path per line, including relative common directories.
    # Preserve spaces and non-ASCII path data. Reject ambiguous output.
    paths = result.stdout.replace('\r\n', '\n').removesuffix('\n').split('\n')
    if result.returncode or len(paths) != 2 or not paths[1] or _canonical(paths[0]) != path:
        raise RepositoryError('Git リポジトリのルートを指定してください')
    directory = Path(paths[1])
    if not directory.is_absolute():
        directory = path / directory
    directory = directory.resolve()
    stat = directory.stat()
    return directory, f'{os.path.normcase(str(directory))}:{stat.st_dev}:{stat.st_ino}'


def _identity(path):
    return _git_identity(path)[1]


def _observed_identity(path):
    result = _git(path, 'rev-parse', '--absolute-git-dir')
    if result.returncode:
        raise RepositoryError('Git リポジトリを確認できません')
    directory = Path(result.stdout.strip()).resolve()
    stat = directory.stat()
    return f'{os.path.normcase(str(path))}:{os.path.normcase(str(directory))}:{stat.st_dev}:{stat.st_ino}'


def _default_branch(path):
    ref = _git(path, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD')
    if ref.returncode == 0:
        return ref.stdout.strip().removeprefix('origin/')
    # The common repository's HEAD is the primary checkout even for linked worktrees.
    common = _git(path, 'rev-parse', '--git-common-dir')
    if common.returncode == 0:
        directory = Path(common.stdout.strip())
        if not directory.is_absolute():
            directory = path / directory
        try:
            head = (directory / 'HEAD').read_text(encoding='utf-8').strip()
            if head.startswith('ref: refs/heads/'):
                return head.removeprefix('ref: refs/heads/')
        except OSError:
            pass
    return None


def read_git_status(path):
    path = _canonical(path)
    _identity(path)
    configured = _git(path, 'config', '--name-only', '--get-regexp', r'^filter\..*\.(clean|process|required)$')
    filters = {line[len('filter.'):].rsplit('.', 1)[0] for line in configured.stdout.splitlines() if line.startswith('filter.') and line.count('.') >= 2}
    overrides = [arg for name in filters for arg in ('-c', f'filter.{name}.clean=', '-c', f'filter.{name}.process=', '-c', f'filter.{name}.required=false')]
    result = _git(path, *overrides, '-c', 'core.untrackedCache=false', 'status', '--porcelain=v1', '-z', '--branch', '--ignore-submodules=all', '--untracked-files=normal')
    if result.returncode:
        raise RepositoryError('Git 状態を取得できません')
    lines = result.stdout.split('\0')
    files = []
    entries = iter(lines)
    for entry in entries:
        if entry.startswith('## ') or len(entry) < 3:
            continue
        files.append({'code': entry[:2], 'path': entry[3:]})
        if 'R' in entry[:2] or 'C' in entry[:2]:
            next(entries, None)  # porcelain -z lists the destination first

    head = _git(path, 'rev-parse', '--verify', 'HEAD')
    return {'available': True, 'clean': not files, 'dirty': bool(files), 'branch': next((x[3:].split('...', 1)[0] for x in lines if x.startswith('## ')), None), 'revision': head.stdout.strip() if head.returncode == 0 else None, 'files': files}


def _discover(root):
    root = _canonical(root)
    result = []
    # Do not traverse symlinks, junctions, or Git metadata. Only invoke Git for markers.
    def directories(path):
        with os.scandir(path) as entries:
            return [Path(e.path) for e in entries if e.name != '.git' and e.is_dir(follow_symlinks=False) and not e.is_symlink() and not getattr(e.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400]
    for child in directories(root):
        for candidate in [child, *directories(child)]:
            if (candidate / '.git').exists():
                result.append(candidate)
    return result


class RepositoryRegistry:
    def __init__(self, session, owner_user_id, workspace_root=None, *, config=None):
        self.config = config
        self.session, self.owner, self.workspace_root = session, owner_user_id, workspace_root
        self._app_index = None

    async def _app_identity_index(self):
        if self._app_index is None:
            with self.session.no_autoflush:
                apps = (await self.session.scalars(select(App))).all()
            paths, identities = {}, {}
            for app in apps:
                app_path = get_app_workspace_path(app.id, workspace_root=self.workspace_root).resolve()
                paths[app_path] = app
                if app_path.is_dir() and (app_path / ".git").exists():
                    try:
                        identities["git:" + await asyncio.to_thread(_identity, app_path)] = app
                    except (RepositoryError, OSError):
                        pass
            self._app_index = paths, identities
        return self._app_index

    async def get(self, repository_id, *, for_update=False):
        query = select(AppRepository).where(AppRepository.id == repository_id, AppRepository.owner_user_id == self.owner)
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        item = await self.session.scalar(query)
        if item is None:
            raise RepositoryError('リポジトリが見つかりません')
        return item

    async def patch(self, item, changes):
        if item.owner_user_id != self.owner:
            raise RepositoryError('リポジトリが見つかりません')
        for key, value in changes.items():
            if key not in {'default_branch', 'push_after_merge'} or (value is None and key != 'default_branch'):
                raise RepositoryError('設定値が不正です')
        branch = changes.get('default_branch')
        if branch is not None:
            check = await asyncio.to_thread(_git, HOME_ROOT, 'check-ref-format', '--branch', branch)
            if check.returncode or branch.startswith('-') or '@{' in branch:
                raise RepositoryError('ブランチ名が不正です')
        for key, value in changes.items():
            setattr(item, key, value)
        return item

    async def resolve(self, repository_id):
        """Read-only, owner-scoped lookup; reject a replaced or moved repository."""
        with self.session.no_autoflush:
            item = await self.get(repository_id)
        if item.kind == 'parent':
            raise RepositoryError('リポジトリではありません')
        if item.kind == 'external' and not item.manual:
            active = await self.session.scalar(select(AppRepositoryParent.repository_id).where(AppRepositoryParent.repository_id == item.id, AppRepositoryParent.excluded.is_(False)).limit(1))
            if not active:
                raise RepositoryError('リポジトリの登録が解除されました')
        return await self._validate_repository(item)

    async def _validate_repository(self, item):
        path = await asyncio.to_thread(_canonical, item.path)
        if item.kind == 'app':
            with self.session.no_autoflush:
                app = await self.session.get(App, item.app_id)
            if app is None or app.owner_user_id != self.owner or path != get_app_workspace_path(app.id, workspace_root=self.workspace_root).resolve():
                raise RepositoryError('App の所有者またはパスが変わりました')
        else:
            if 'git:' + await asyncio.to_thread(_identity, path) != item.identity:
                raise RepositoryError('リポジトリの実体が変わりました')
            paths, identities = await self._app_identity_index()
            if path in paths or item.identity in identities:
                raise RepositoryError('App の登録を使用してください')
        if item.observed_identity and await asyncio.to_thread(_observed_identity, path) != item.observed_identity:
            raise RepositoryError('リポジトリの場所または実体が変わりました')
        return path

    async def validate_child(self, parent_id, child_id):
        """Validate an explicit parent-child operation, including restoration."""
        parent = await self.get(parent_id)
        child = await self.get(child_id)
        if parent.kind != 'parent':
            raise RepositoryError('親フォルダではありません')
        link = await self.session.get(AppRepositoryParent, (parent_id, child_id))
        if child.kind != 'external' or link is None:
            raise RepositoryError('親子関係が見つかりません')
        root = await asyncio.to_thread(_canonical, parent.path)
        if parent.identity != 'parent:' + os.path.normcase(str(root)):
            raise RepositoryError('親フォルダの実体が変わりました')
        path = await self._validate_repository(child)
        candidates = await asyncio.to_thread(_discover, root)
        if path not in [await asyncio.to_thread(_canonical, candidate) for candidate in candidates]:
            raise RepositoryError('親子の実体が一致しません')
        return child, link, path

    async def _ensure_savepoint_transaction(self):
        # SQLite legacy mode does not BEGIN for SELECT or SAVEPOINT; releasing
        # the first savepoint would otherwise commit the caller's transaction.
        connection = await self.session.connection()
        if connection.dialect.name == 'sqlite':
            driver = connection.sync_connection.connection.driver_connection
            if not driver.in_transaction:
                await connection.exec_driver_sql('BEGIN')

    async def _find(self, identity):
        return await self.session.scalar(select(AppRepository).where(AppRepository.owner_user_id == self.owner, AppRepository.identity == identity))

    async def register(self, kind, path, *, manual=True):
        path = await asyncio.to_thread(_canonical, path)
        if kind not in ('external', 'parent'):
            raise RepositoryError('種別が不正です')
        identity = 'parent:' + os.path.normcase(str(path)) if kind == 'parent' else 'git:' + await asyncio.to_thread(_identity, path)
        if kind == 'external':
            paths, identities = await self._app_identity_index()
            app = paths.get(path) or identities.get(identity)
            if app:
                if app.owner_user_id != self.owner:
                    raise RepositoryError('他の所有者の App です')
                await self.sync_apps()
                return await self._find('app:' + str(app.id))
        item = await self._find(identity)
        if item is None:
            branch = await asyncio.to_thread(_default_branch, path) if kind == 'external' else None
            remote = await asyncio.to_thread(_git, path, 'remote') if kind == 'external' else None
            own_repo = False
            if kind == 'external':
                try:
                    own_repo = identity == 'git:' + await asyncio.to_thread(_identity, HOME_ROOT)
                except (RepositoryError, OSError):
                    pass
            item = AppRepository(owner_user_id=self.owner, kind=kind, path=str(path), identity=identity, observed_identity=await asyncio.to_thread(_observed_identity, path) if kind == 'external' else None, manual=manual, default_branch=branch, auto_integrate=True, push_after_merge=bool(own_repo and remote and remote.returncode == 0 and remote.stdout.strip()))
            await self._ensure_savepoint_transaction()
            try:
                async with self.session.begin_nested():
                    self.session.add(item)
                    await self.session.flush()
            except IntegrityError:
                item = await self._find(identity)
                if item is None:
                    raise
        if manual:
            item.manual = True
        if kind == 'parent':
            await self.rescan(item.id)
        return item

    async def sync_apps(self):
        apps = (await self.session.scalars(select(App).where(App.owner_user_id == self.owner))).all()
        active = set()
        for app in apps:
            identity = 'app:' + str(app.id); active.add(identity)
            item = await self._find(identity)
            path = str(get_app_workspace_path(app.id, workspace_root=self.workspace_root))
            observed = None
            if Path(path).is_dir() and (Path(path) / '.git').exists():
                try:
                    observed = await asyncio.to_thread(_observed_identity, Path(path).resolve())
                except (RepositoryError, OSError):
                    pass
            if item is None and observed:
                try:
                    git_identity = 'git:' + await asyncio.to_thread(_identity, Path(path).resolve())
                    item = await self._find(git_identity)
                    if item is not None:
                        await self.session.execute(delete(AppRepositoryParent).where(AppRepositoryParent.repository_id == item.id))
                        item.kind = 'app'
                        item.identity = identity
                        item.app_id = app.id
                        item.path = path
                        item.observed_identity = observed
                        item.manual = False
                        if item.default_branch is None:
                            item.default_branch = await asyncio.to_thread(_default_branch, Path(path).resolve()) or 'main'
                except (RepositoryError, OSError):
                    pass
            if item is None:
                await self._ensure_savepoint_transaction()
                try:
                    async with self.session.begin_nested():
                        self.session.add(AppRepository(owner_user_id=self.owner, kind='app', path=path, identity=identity, observed_identity=observed, app_id=app.id, archived=app.archived_at is not None, manual=False, default_branch=(await asyncio.to_thread(_default_branch, Path(path).resolve()) if observed else None) or 'main', auto_integrate=True, push_after_merge=False))
                        await self.session.flush()
                except IntegrityError:
                    item = await self._find(identity)
            if item is not None:
                item.path = path; item.archived = app.archived_at is not None
                if item.observed_identity is None:
                    item.observed_identity = observed
        old = (await self.session.scalars(select(AppRepository).where(AppRepository.owner_user_id == self.owner, AppRepository.kind == 'app'))).all()
        for item in old:
            if item.identity not in active:
                await self.session.delete(item)
        await self.session.flush()

    async def describe(self, item):
        links = (await self.session.scalars(select(AppRepositoryParent).where(AppRepositoryParent.repository_id == item.id, AppRepositoryParent.excluded.is_(False)))).all() if item.kind == 'external' else []
        item.source = ('manual' if item.manual else 'scan') if item.kind == 'external' else item.kind
        item.parent_id = links[0].parent_id if links else None
        parent = await self.session.get(AppRepository, item.parent_id) if item.parent_id else None
        item.parent_path = parent.path if parent else None
        app = await self.session.get(App, item.app_id) if item.app_id else None
        item.name = app.name if app else Path(item.path).name
        return item

    async def list(self, *, include_external=True):
        await self.sync_apps()
        parents = (await self.session.scalars(select(AppRepository).where(AppRepository.owner_user_id == self.owner, AppRepository.kind == 'parent'))).all() if include_external else []
        for parent in parents:
            await self.rescan(parent.id)
        items = (await self.session.scalars(select(AppRepository).where(AppRepository.owner_user_id == self.owner).order_by(AppRepository.path))).all()
        parent_links = (await self.session.scalars(select(AppRepositoryParent).where(AppRepositoryParent.parent_id.in_([p.id for p in parents])))).all() if parents else []
        for parent in parents:
            parent.excluded_count = sum(1 for link in parent_links if link.parent_id == parent.id and link.excluded)
        visible = []
        for item in items:
            if item.kind == 'external':
                if not include_external:
                    continue
                links = (await self.session.scalars(select(AppRepositoryParent).where(AppRepositoryParent.repository_id == item.id))).all()
                active = [link for link in links if not link.excluded]
                if not item.manual and not active:
                    continue
                item.source = 'manual' if item.manual else 'scan'
                item.parent_id = active[0].parent_id if active else None
                parent = await self.session.get(AppRepository, item.parent_id) if item.parent_id else None
                item.parent_path = parent.path if parent else None
            else:
                item.source = item.kind; item.parent_id = None; item.parent_path = None
            app = await self.session.get(App, item.app_id) if item.app_id else None
            item.name = app.name if app else Path(item.path).name
            visible.append(item)
        return visible

    async def rescan(self, repository_id):
        parent = await self.get(repository_id)
        if parent.kind != 'parent':
            raise RepositoryError('親フォルダではありません')
        try:
            candidates = await asyncio.to_thread(_discover, parent.path)
        except (RepositoryError, OSError) as exc:
            parent.scan_error = str(exc)
            return parent
        parent.scan_error = None
        seen = set()
        for path in candidates:
            try:
                item = await self.register('external', str(path), manual=False)
            except (RepositoryError, OSError):
                continue
            if item.kind != 'external':
                continue
            seen.add(item.id)
            if await self.session.get(AppRepositoryParent, (parent.id, item.id)) is None:
                await self._ensure_savepoint_transaction()
                try:
                    async with self.session.begin_nested():
                        self.session.add(AppRepositoryParent(parent_id=parent.id, repository_id=item.id, excluded=False))
                        await self.session.flush()
                except IntegrityError:
                    pass
        links = (await self.session.scalars(select(AppRepositoryParent).where(AppRepositoryParent.parent_id == parent.id))).all()
        for link in links:
            if link.repository_id not in seen and not link.excluded:
                await self.session.delete(link)
        await self.session.flush()
        await self._prune()
        return parent

    async def _prune(self):
        items = (await self.session.scalars(select(AppRepository).where(AppRepository.owner_user_id == self.owner, AppRepository.kind == 'external', AppRepository.manual.is_(False)))).all()
        for item in items:
            if not await self.session.scalar(select(AppRepositoryParent.parent_id).where(AppRepositoryParent.repository_id == item.id).limit(1)):
                await self.session.delete(item)

    async def delete(self, repository_id):
        item = await self.get(repository_id, for_update=True)
        if item.kind == 'parent':
            await self.session.execute(delete(AppRepositoryParent).where(AppRepositoryParent.parent_id == item.id))
            await self.session.delete(item)
        elif item.kind == 'external':
            item.manual = False
            links = (await self.session.scalars(select(AppRepositoryParent).where(AppRepositoryParent.repository_id == item.id))).all()
            for link in links:
                link.excluded = True
        else:
            raise RepositoryError('既存 App は登録解除できません')
        await self.session.flush()
        await self._prune()
