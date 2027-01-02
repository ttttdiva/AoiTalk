"""Integrate a reviewed Git commit and separately remove its worktree.

Callers must resolve repository and worktree identities from trusted server records.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
import hashlib
import json
import stat
import time
from urllib.parse import urlsplit
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from typing import Callable

from src.services.app_repository_git_settings import safe_git_settings, trusted_credential_helper

#: 後片付けを止める理由にしない、仕事が作った再生成できるキャッシュディレクトリ名。
_DISPOSABLE_CACHE_DIRS = frozenset({'__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache'})


def _is_disposable_cache_entry(entry: str) -> bool:
    """git status --porcelain=v1 -z --ignored の 1 行が再生成できるキャッシュの無視指定なら True。"""
    if not entry.startswith('!! '):
        return False
    rel = entry[3:].rstrip('/')
    if not rel:
        return False
    parts = PurePosixPath(rel).parts
    if '..' in parts or (parts and parts[0] == '/'):
        return False
    return any(part in _DISPOSABLE_CACHE_DIRS for part in parts)


class _ValidationError(ValueError):
    pass


@dataclass(frozen=True)
class IntegrationResult:
    state: str
    reason: str
    target_sha: str | None = None
    remote_sha: str | None = None
    #: Git proved that ``reviewed_sha`` was already in the target history.
    #: This is separate from any owner/proxy approval record.
    already_integrated: bool = False
    # Set only for pre-publication, job-owned recovery opportunities.
    recovery: str | None = None


class AppRepositoryIntegration:
    def __init__(self, repo: str | Path, worktree: str | Path | None, branch: str,
                 reviewed_sha: str, target_branch: str, push: bool = False,
                 remote: str | None = None, *, restrict_target_checkout: bool = False,
                 expected_target_sha: str | None = None, expected_destination_hash: str | None = None,
                 require_fast_forward: bool = False, adopt_reviewed_target_changes: bool = False,
                 job_result_integrated: Callable[[str, str], bool] | None = None) -> None:
        self.repo = Path(repo).resolve()
        self.worktree = Path(worktree).absolute() if worktree is not None else None
        self.branch = branch
        self.reviewed_sha = reviewed_sha.lower()
        self.target_branch = target_branch
        self.push = push
        self.remote = remote
        self.restrict_target_checkout = restrict_target_checkout
        self.expected_target_sha = expected_target_sha
        self.expected_destination_hash = expected_destination_hash
        self.require_fast_forward = require_fast_forward
        self.adopt_reviewed_target_changes = adopt_reviewed_target_changes
        self.job_result_integrated = job_result_integrated
        self._selected_remote: str | None = None

    def _git(self, *args: str, cwd: Path | None = None, check: bool = True, https_auth: bool = False, allow_hooks: bool = False, index_path: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        for key in list(env):
            if key.startswith(('GIT_', 'GCM_')) or key in ('SSH_ASKPASS', 'SSH_ASKPASS_REQUIRE'):
                del env[key]
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='Never', GCM_GUI_PROMPT='false',
                   SSH_ASKPASS_REQUIRE='never', GIT_OPTIONAL_LOCKS='0', GIT_NO_REPLACE_OBJECTS='1',
                   GIT_ATTR_NOSYSTEM='1', GIT_NO_LAZY_FETCH='1',
                   GIT_SSH_COMMAND='ssh -F none')
        if index_path is not None:
            env['GIT_INDEX_FILE'] = str(index_path)
        helper = trusted_credential_helper() if https_auth and self.push else None
        helper_args = ['-c', 'credential.helper=' + helper.replace(' ', r'\ ')] if helper else []
        hooks_args = [] if allow_hooks else ['-c', 'core.hooksPath=' + os.devnull]
        return subprocess.run(['git', *safe_git_settings(cwd or self.repo, env), *hooks_args,
                               '-c', 'core.fsmonitor=false', '-c', 'core.attributesFile=' + os.devnull,
                               '-c', 'credential.helper=', *helper_args, '-c', 'push.gpgSign=false',
                               '-c', 'push.recurseSubmodules=no', '-c', 'maintenance.auto=false',
                               '-c', 'gc.auto=0', '-c', 'protocol.allow=never',
                               '-c', 'protocol.file.allow=always', '-c', 'protocol.https.allow=always',
                               '-c', 'http.followRedirects=false',
                               '-c', 'protocol.ssh.allow=always',
                               '-C', str(cwd or self.repo), *args], env=env,
                              text=True, encoding='utf-8', errors='replace', timeout=60, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=check)

    def _ref(self, branch: str) -> str:
        if not branch or branch.startswith('-') or branch.startswith('refs/'):
            raise _ValidationError('ブランチ名が不正です')
        ref = 'refs/heads/' + branch
        self._git('check-ref-format', ref)
        return ref

    def _oid(self, ref: str) -> str | None:
        result = self._git('show-ref', '--verify', '--hash', ref, check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    def _ancestor(self, first: str, second: str) -> bool:
        return self._git('merge-base', '--is-ancestor', first, second, check=False).returncode == 0

    def _includes_result(self, target: str) -> bool:
        return self._ancestor(self.reviewed_sha, target) or (
            self.job_result_integrated is not None and self.job_result_integrated(self.reviewed_sha, target)
        )

    def _worktrees(self) -> list[dict[str, str]]:
        output = self._git('worktree', 'list', '--porcelain', '-z').stdout
        result: list[dict[str, str]] = []
        for record in output.split('\0\0'):
            entry = {}
            for item in record.split('\0'):
                key, _, value = item.partition(' ')
                if key:
                    entry[key] = value
            if entry:
                result.append(entry)
        return result

    def _validate(self, require_worktree: bool = True) -> tuple[str, str, list[dict[str, str]]]:
        branch_ref, target_ref = self._ref(self.branch), self._ref(self.target_branch)
        top = self._git('rev-parse', '--path-format=absolute', '--show-toplevel').stdout.strip()
        if not top or Path(top).resolve() != self.repo:
            raise _ValidationError('対象リポジトリのルートが一致しません')
        if branch_ref == target_ref or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', self.reviewed_sha):
            raise _ValidationError('レビュー済みコミットまたはブランチが不正です')
        if self._git('cat-file', '-t', self.reviewed_sha).stdout.strip() != 'commit':
            raise _ValidationError('レビュー済みオブジェクトはコミットではありません')
        # Repository-defined merge and checkout drivers may execute arbitrary commands.
        drivers = self._git('config', '--get-regexp', r'^(merge\..*\.driver|filter\..*\.(clean|smudge|process))$', check=False)
        if drivers.returncode == 0:
            raise _ValidationError('実行型の merge または filter 設定は未対応です')
        config = self._git('config', '--local', '--no-includes', '--list', check=False).stdout
        if re.search(r'(?im)^(?:include(?:if)?\.|url\.|core\.sshcommand=|core\.gitproxy=|credential\.|http\..*(?:proxy|extraheader|followredirects)=|remote\..*\.(?:proxy|uploadpack|receivepack|vcs)=|extensions\.partialclone=)', config):
            raise _ValidationError('未対応の実行設定があります')
        trees = self._worktrees()
        matches = [x for x in trees if self.worktree is not None and Path(x['worktree']).resolve() == self.worktree.resolve()]
        if require_worktree and self.worktree is None:
            if any(x.get('branch') == branch_ref for x in trees):
                raise _ValidationError('作業ブランチが別の worktree で使用中です')
            if self._oid(branch_ref) != self.reviewed_sha:
                raise _ValidationError('作業ブランチが進んだか存在しません')
        elif require_worktree:
            if not matches or Path(trees[0]['worktree']).resolve() == self.worktree.resolve():
                raise _ValidationError('作業場所がないか primary です')
            if self.worktree.is_symlink() or matches[0].get('branch') != branch_ref:
                raise _ValidationError('作業場所の識別情報が変わりました')
            common = self._git('rev-parse', '--path-format=absolute', '--git-common-dir', cwd=self.worktree).stdout.strip()
            expected = self._git('rev-parse', '--path-format=absolute', '--git-common-dir').stdout.strip()
            if Path(common).resolve() != Path(expected).resolve():
                raise _ValidationError('リポジトリが一致しません')
            worktree_top = self._git('rev-parse', '--path-format=absolute', '--show-toplevel', cwd=self.worktree).stdout.strip()
            if not worktree_top or Path(worktree_top).resolve() != self.worktree.resolve():
                raise _ValidationError('作業場所のルートが一致しません')
            if self._oid(branch_ref) != self.reviewed_sha or self._git('rev-parse', 'HEAD', cwd=self.worktree).stdout.strip() != self.reviewed_sha:
                raise _ValidationError('作業ブランチが進みました')
        return branch_ref, target_ref, trees

    @contextmanager
    def _lock(self):
        common = self._git('rev-parse', '--path-format=absolute', '--git-common-dir').stdout.strip()
        path = Path(common) / 'aoitalk-integration.lock'
        with open(path, 'a+b') as handle:
            if os.name == 'nt':
                import msvcrt
                while True:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.05)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == 'nt':
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def integrate(self) -> IntegrationResult:
        try:
            with self._lock():
                if self.push and self.job_result_integrated is not None:
                    return self._publish_job_locked()
                return self._integrate_locked()
        except _ValidationError as exc:
            return IntegrationResult('awaiting_integration', str(exc))
        except (ValueError, OSError, subprocess.SubprocessError):
            return IntegrationResult('awaiting_integration', 'ロックまたは Git の検証に失敗しました')

    def prepare_combined_candidate(self, target: str, *, previous_target: str | None = None) -> str | None:
        """Create an unreferenced candidate; neither checkout nor target is changed."""
        try:
            with self._lock():
                _, target_ref, trees = self._validate()
                if self.worktree is None or self._source_issue():
                    return None
                if self._oid(target_ref) != target or self._ancestor(target, self.reviewed_sha) or self._ancestor(self.reviewed_sha, target):
                    return None
                if previous_target and (previous_target == target or not self._ancestor(previous_target, target)):
                    return None
                checkout = next((Path(x['worktree']) for x in trees if x.get('branch') == target_ref), None)
                # Candidate construction uses committed objects only and
                # never mutates the checkout. Unrelated local edits are not
                # a reason to prevent preparation and independent review.
                if checkout and self.restrict_target_checkout and checkout.resolve() != self.repo:
                    return None
                merge = self._git('merge-tree', '--write-tree', target, self.reviewed_sha, check=False)
                if merge.returncode or not merge.stdout.splitlines():
                    return None
                return self._git('-c', 'user.name=AoiTalk', '-c', 'user.email=aoitalk@invalid',
                                 'commit-tree', merge.stdout.splitlines()[0], '-p', target, '-p', self.reviewed_sha,
                                 '-m', 'Review combined work').stdout.strip()
        except (ValueError, OSError, subprocess.SubprocessError):
            return None

    def apply_combined_candidate(self, source: str, target: str, candidate: str) -> bool:
        """Advance only the owned worktree, accepting a retry after a completed advance."""
        if not all(isinstance(sha, str) and re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', sha)
                   for sha in (source, target, candidate)):
            return False
        try:
            with self._lock():
                parents = self._git('rev-list', '--parents', '-n', '1', candidate).stdout.strip().split()
                if parents != [candidate, target, source] or self.worktree is None:
                    return False
                current = self._oid(self._ref(self.branch))
                if current not in {source, candidate}:
                    return False
                self.reviewed_sha = current
                self._validate()
                if self._source_issue():
                    return False
                if current == candidate:
                    return True
                return self._git('merge', '--ff-only', '--no-edit', '--no-overwrite-ignore', candidate,
                                 cwd=self.worktree, check=False).returncode == 0
        except (ValueError, OSError, subprocess.SubprocessError):
            return False

    def observe_pushed(self) -> IntegrationResult | None:
        """Verify a direct push from an isolated checkout without updating local refs."""
        with self._lock():
            _, target_ref, _ = self._validate(require_worktree=False)
            return self._confirmed_job_push(target_ref, self._read_remote_commit(target_ref))

    def _read_remote_commit(self, target_ref: str) -> str | None:
        remote = self._remote_oid(target_ref)
        if remote and not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', remote):
            raise _ValidationError('リモートの SHA が不正です')
        if remote and self._git('cat-file', '-t', remote, check=False).stdout.strip() != 'commit':
            url = self._remote_url()
            # Fetch objects from the actual push destination, leaving every local ref alone.
            fetched = self._git('fetch', '--no-tags', '--no-recurse-submodules', '--no-auto-maintenance',
                                '--no-write-fetch-head', '--', url, remote, check=False,
                                https_auth=url.startswith('https://'))
            if fetched.returncode or self._git('cat-file', '-t', remote, check=False).stdout.strip() != 'commit':
                raise _ValidationError('リモートのコミットを照合できません')
        return remote

    def _confirmed_job_push(self, target_ref: str, remote: str | None) -> IntegrationResult | None:
        if remote and self._includes_result(remote):
            return IntegrationResult('remote_confirmed', '指定されたリモートブランチに成果を確認しました',
                                     self._oid(target_ref), remote, True)
        return None

    def _publish_job_locked(self) -> IntegrationResult:
        _, target_ref, _ = self._validate(require_worktree=False)
        remote = self._read_remote_commit(target_ref)
        for _ in range(2):
            confirmed = self._confirmed_job_push(target_ref, remote)
            if confirmed:
                return confirmed
            _, _, trees = self._validate()
            if issue := self._source_issue():
                return issue
            old = self._oid(target_ref)
            if not old:
                raise _ValidationError('統合先ブランチがありません')
            checkout = next((Path(x['worktree']) for x in trees if x.get('branch') == target_ref), None)
            if checkout and self.restrict_target_checkout and checkout.resolve() != self.repo:
                return IntegrationResult('awaiting_integration', '統合先の checkout が認可された作業場所の外にあります', old)
            base = old
            if remote and not self._ancestor(remote, old):
                if not self._ancestor(old, remote):
                    return IntegrationResult('awaiting_integration', 'ローカルとリモートの統合先が分岐しました', old, remote)
                base = remote
            new = self._job_publication_candidate(base)
            if not new:
                return IntegrationResult('awaiting_integration', '統合先の変更と成果が競合しました', old, remote,
                                         recovery='merge_conflict')
            if self._oid(target_ref) != old:
                continue
            if remote and not self._ancestor(remote, new):
                return IntegrationResult('awaiting_integration', 'リモートへ早送りできません', old, remote)
            # Bind the push to the inspected ref, after proving this is a fast-forward.
            # Confirm the actual destination even when the transport reports a failure.
            try:
                self._send_target(new, target_ref, expected_remote=remote or '')
            except subprocess.TimeoutExpired:
                pass
            observed = self._read_remote_commit(target_ref)
            confirmed = self._confirmed_job_push(target_ref, observed)
            if confirmed:
                if observed == new and self._advance_job_target(target_ref, old, new):
                    return IntegrationResult('awaiting_cleanup', '反映済み', new, new)
                return confirmed
            if observed == remote:
                break
            if remote and (not observed or not self._ancestor(remote, observed)):
                return IntegrationResult('awaiting_integration', 'リモートの統合先が削除または書き換えられました',
                                         self._oid(target_ref), observed)
            remote = observed
        return IntegrationResult('awaiting_integration', 'push に失敗したか remote が変更されました',
                                 self._oid(target_ref), remote)

    def _job_publication_candidate(self, base: str) -> str | None:
        if self._includes_result(base):
            return base
        if self._ancestor(base, self.reviewed_sha):
            return self.reviewed_sha
        return self._merge_result_commit(base)

    def _merge_result_commit(self, base: str) -> str | None:
        merge = self._git('merge-tree', '--write-tree', base, self.reviewed_sha, check=False)
        if merge.returncode or not merge.stdout.splitlines():
            return None
        return self._git('-c', 'user.name=AoiTalk', '-c', 'user.email=aoitalk@invalid',
                         'commit-tree', merge.stdout.splitlines()[0], '-p', base, '-p', self.reviewed_sha,
                         '-m', 'Integrate reviewed work').stdout.strip()

    def _advance_job_target(self, target_ref: str, old: str, new: str) -> bool:
        if self._oid(target_ref) == new:
            return True
        # A checkout may have appeared while the remote was being updated.
        checkout = next((Path(x['worktree']) for x in self._worktrees() if x.get('branch') == target_ref), None)
        if checkout and self.restrict_target_checkout and checkout.resolve() != self.repo:
            return False
        if checkout is None:
            self._git('update-ref', target_ref, new, old, check=False)
        elif (self._oid(target_ref) == old and self._git('symbolic-ref', '--quiet', 'HEAD',
                cwd=checkout, check=False).stdout.strip() == target_ref):
            self._git('merge', '--ff-only', '--no-edit', '--no-autostash', '--no-overwrite-ignore',
                      new, cwd=checkout, check=False)
        return self._oid(target_ref) == new

    def _reviewed_local_snapshot(self, checkout: Path, old: str, new: str) -> tuple[str, list[str]] | None:
        """Find the model's independently reviewed, exact target-local side commit.

        A recovery worker creates a separate commit directly on old and merges it
        into its own branch. The normal QA gate reviews the combined commit. Never
        infer adoption from a report, a filename pattern, or a plain dirty status.
        Reconstruct the selected tree with a temporary index; do not modify the
        real index, working files, refs, or include other local changes here.
        """
        if self._git('ls-files', '--unmerged', '-z', cwd=checkout).stdout:
            return None
        history = self._git('rev-list', '--parents', '--ancestry-path', f'{old}..{new}').stdout.splitlines()
        first_parent = set(self._git('rev-list', '--first-parent', f'{old}..{new}').stdout.splitlines())
        common = Path(self._git('rev-parse', '--path-format=absolute', '--git-common-dir').stdout.strip())
        candidates = []
        for line in history:
            parts = line.split()
            if len(parts) != 2 or parts[1] != old or parts[0] in first_parent:
                continue
            snapshot = parts[0]
            paths = self._git('diff', '--name-only', '-z', '--no-renames', old, snapshot).stdout.split('\0')[:-1]
            if not paths:
                continue
            # Literal pathspecs; no traversal, junction, symlink or submodule adoption.
            def regular_path(name):
                rel = PurePosixPath(name)
                if not rel.parts or rel.is_absolute() or '..' in rel.parts or ':' in name or '\\' in name:
                    return False
                current = checkout
                for part in rel.parts:
                    current = current / part
                    try:
                        info = current.lstat()
                    except FileNotFoundError:
                        continue
                    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                        return False
                return not current.exists() or current.is_file()

            if not all(regular_path(name) for name in paths):
                continue
            specs = [':(literal)' + name for name in paths]
            entries = self._git('ls-tree', '-r', '-z', snapshot, '--', *specs).stdout.split('\0')
            if any(entry and not entry.startswith(('100644 blob ', '100755 blob ')) for entry in entries):
                continue
            # Any pre-existing staged change on these paths must already match
            # the adopted commit; never replace a distinct staging decision.
            staged = self._git('diff', '--cached', '--name-only', '-z', '--no-renames', old, '--', *specs, cwd=checkout).stdout.split('\0')[:-1]
            if staged and self._git('diff', '--cached', '--quiet', snapshot, '--', *[':(literal)' + name for name in staged], cwd=checkout, check=False).returncode:
                continue
            with tempfile.TemporaryDirectory(prefix='aoitalk-adopt-', dir=common) as scratch:
                index = Path(scratch) / 'index'
                self._git('read-tree', old, cwd=checkout, index_path=index)
                added = self._git('add', '-A', '--', *specs, cwd=checkout, index_path=index, check=False)
                if added.returncode:
                    continue
                actual_tree = self._git('write-tree', cwd=checkout, index_path=index).stdout.strip()
                expected_tree = self._git('rev-parse', f'{snapshot}^{{tree}}').stdout.strip()
                if actual_tree == expected_tree:
                    candidates.append((snapshot, specs))
        return candidates[0] if len(candidates) == 1 else None

    def _advance_reviewed_local_snapshot(self, checkout: Path, target_ref: str, old: str, new: str) -> str | None:
        selected = self._reviewed_local_snapshot(checkout, old, new)
        if selected is None or self._oid(target_ref) != old:
            return None
        snapshot, specs = selected
        if self._git('symbolic-ref', '--quiet', 'HEAD', cwd=checkout, check=False).stdout.strip() != target_ref:
            return None
        # The chosen local contents exactly equal an ancestor of the reviewed
        # result. Stage only those approved paths; leave other index/worktree
        # entries alone. Git's own fast-forward checks preserve concurrent edits.
        staged = self._git('restore', '--staged', f'--source={snapshot}', '--', *specs, cwd=checkout, check=False)
        if staged.returncode:
            return None
        result = self._git('merge', '--ff-only', '--no-edit', '--no-autostash', '--no-overwrite-ignore', snapshot, cwd=checkout, check=False)
        # A failed fast-forward retains the exact selected staged contents for a
        # safe retry. No stash, reset, force update or unrelated commit is used.
        return snapshot if result.returncode == 0 and self._oid(target_ref) == snapshot else None

    def _failed_fast_forward(self, checkout: Path, old: str, new: str) -> IntegrationResult:
        lock = self._git('rev-parse', '--path-format=absolute', '--git-path', 'index.lock', cwd=checkout)
        if Path(lock.stdout.strip()).is_file():
            return IntegrationResult('awaiting_integration', '統合先のGitインデックスがロックされています',
                                     old, recovery='target_locked')
        # Git already refused to advance. Only identify a local edit as a
        # blocker when it actually touches the incoming change.
        changes = self._git('diff', '--name-only', '--no-renames', '-z', old, new).stdout
        incoming = {os.path.normcase(p) for p in changes.split('\0') if p}
        status = self._git('status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=all',
                           cwd=checkout).stdout
        for entry in status.split('\0'):
            if entry and os.path.normcase(entry[3:]) in incoming:
                return IntegrationResult('awaiting_integration', f'統合先の既存変更と重複しています: {entry[3:]}',
                                         old, recovery='target_dirty')
        return IntegrationResult('awaiting_integration', '統合先を早送りできませんでした', old,
                                 recovery='fast_forward_failed')

    def _integrate_locked(self) -> IntegrationResult:
        try:
            _, target_ref, trees = self._validate()
            if issue := self._source_issue():
                return issue
            old = self._oid(target_ref)
            if not old:
                raise _ValidationError('統合先ブランチがありません')
            if self.expected_target_sha is not None:
                # The mutation may have landed before the enclosing Job transaction committed.
                if old not in {self.expected_target_sha, self.reviewed_sha}:
                    raise _ValidationError('独立審査後に統合先の SHA が変わりました')
                if self.push:
                    self._remote_url()
            checkout = next((Path(x['worktree']) for x in trees if x.get('branch') == target_ref), None)
            if checkout and self.restrict_target_checkout and checkout.resolve() != self.repo:
                return IntegrationResult('awaiting_integration', '統合先の checkout が認可されたリポジトリの作業場所の外にあります', old)
            # Git itself checks whether a fast-forward would overwrite
            # existing local edits. A blanket dirty check blocks independent
            # work even when the paths do not overlap. Never stash/reset or
            # force-update another checkout.
            already_integrated = self._includes_result(old)
            if already_integrated:
                new = old
            elif self._ancestor(old, self.reviewed_sha):
                new = self.reviewed_sha
            else:
                if self.require_fast_forward:
                    return IntegrationResult('awaiting_integration', '並行作業で統合先が更新されました。最新の統合先を取り込んで再検証してください', old, recovery='target_advanced')
                new = self._merge_result_commit(old)
                if not new:
                    return IntegrationResult('awaiting_integration', '統合の競合または merge が利用できません', old, recovery='merge_conflict')
            if new != old:
                if checkout:
                    current_target = self._oid(target_ref)
                    current_branch = self._git(
                        'symbolic-ref', '--quiet', '--short', 'HEAD', cwd=checkout, check=False,
                    )
                    if current_target != old or current_branch.returncode != 0 or current_branch.stdout.strip() != self.target_branch:
                        return IntegrationResult('awaiting_integration', '統合先ブランチが並行更新されました', current_target or old)
                    result = self._git('merge', '--ff-only', '--no-edit', '--no-autostash', '--no-overwrite-ignore', new, cwd=checkout, check=False)
                    if result.returncode and self.adopt_reviewed_target_changes and self.expected_target_sha is None:
                        adopted = self._advance_reviewed_local_snapshot(checkout, target_ref, old, new)
                        if adopted:
                            old = adopted
                            result = self._git('merge', '--ff-only', '--no-edit', '--no-autostash', '--no-overwrite-ignore', new, cwd=checkout, check=False)
                    if result.returncode:
                        current = self._oid(target_ref)
                        if current and current != old:
                            return IntegrationResult('awaiting_integration', '統合先が並行更新されました', current, recovery='target_advanced')
                        return self._failed_fast_forward(checkout, old, new)
                else:
                    result = self._git('update-ref', target_ref, new, old, check=False)
                    if result.returncode:
                        return IntegrationResult('awaiting_integration', '統合先ブランチが進みました', self._oid(target_ref))
            # The target may be checked out and may have advanced while Git
            # was doing the merge.  Record the ref observed after the mutation
            # and require the reviewed object to remain in its actual history.
            observed_target = self._oid(target_ref)
            if not observed_target or not self._includes_result(observed_target):
                return IntegrationResult('awaiting_integration', '統合先のレビュー対象 SHA を再確認できません', observed_target)
            if self.push and observed_target != new:
                return IntegrationResult('awaiting_integration', '統合先が並行更新されたため push を保留しました', observed_target)
            remote_sha = None
            if self.push:
                remote_sha = self._push_target(observed_target, target_ref)
                if remote_sha != observed_target:
                    return IntegrationResult('awaiting_integration', 'push に失敗したか remote が変更されました', observed_target)
            reason = 'レビュー済み SHA は既に統合先の履歴に含まれています' if already_integrated else '反映済み'
            return IntegrationResult('awaiting_cleanup', reason, observed_target, remote_sha, already_integrated)
        except _ValidationError as exc:
            return IntegrationResult('awaiting_integration', str(exc), None)
        except (ValueError, OSError, subprocess.SubprocessError):
            return IntegrationResult('awaiting_integration', 'Git の検証または操作に失敗しました', None)

    def _resolve_remote(self) -> str:
        if self.remote is not None:
            return self.remote
        if self._selected_remote is not None:
            return self._selected_remote
        remotes = self._git('remote', check=False).stdout.splitlines()
        tracking = self._git('config', '--local', '--get-all',
                             f'branch.{self.target_branch}.remote', check=False).stdout.splitlines()
        valid = lambda name: bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name))
        if len(tracking) == 1 and valid(tracking[0]) and tracking[0] in remotes:
            selected = tracking[0]
        elif 'origin' in remotes:
            selected = 'origin'
        elif len(remotes) == 1 and valid(remotes[0]):
            selected = remotes[0]
        else:
            raise _ValidationError('push 先の remote を一意に決められません')
        self._selected_remote = selected
        return selected

    def _remote_url(self) -> str:
        remote = self._resolve_remote()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', remote):
            raise _ValidationError('remote 名が不正です')
        # Reject repository-configured commands and URL rewriting before any transport.
        config = self._git('config', '--local', '--list', check=False).stdout
        if re.search(r'(?im)^(?:include(?:if)?\.|url\.|core\.sshcommand=|core\.gitproxy=|credential\.|http\..*(?:proxy|extraheader|followredirects)=|remote\..*\.(?:proxy|uploadpack|receivepack)=)', config):
            raise _ValidationError('未対応の転送設定があります')
        urls = self._git('config', '--local', '--get-all', f'remote.{remote}.url', check=False).stdout.splitlines()
        pushes = self._git('config', '--local', '--get-all', f'remote.{remote}.pushurl', check=False).stdout.splitlines()
        urls = pushes or urls
        if len(urls) != 1:
            raise _ValidationError('remote の経路を一意に決められません')
        url = urls[0]
        parsed = urlsplit(url)
        https = parsed.scheme == 'https' and bool(parsed.hostname) and '@' not in parsed.netloc and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
        ssh = parsed.scheme == 'ssh' and bool(parsed.hostname) and not parsed.password and bool(parsed.path)
        scp = bool(re.fullmatch(r'(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9._-]+:[A-Za-z0-9._/~+-][A-Za-z0-9._/~+-]*', url)) and not re.match(r'^[A-Za-z]:[/\\]', url)
        local = bool(re.fullmatch(r'[A-Za-z0-9._/\\: -]+', url)) and not url.startswith(('\\\\', '//', '-')) and ('://' not in url) and not scp
        if not (local or https or ssh or scp) or any(c in url for c in '\r\n') or url.startswith('-'):
            raise _ValidationError('未対応の remote 経路です')
        destination = str((self.repo / url).resolve()) if local else url
        if self.expected_destination_hash is not None and hashlib.sha256(destination.encode("utf-8")).hexdigest() != self.expected_destination_hash:
            raise _ValidationError('独立審査後に push 先が変わりました')
        return destination

    def publication_remote(self) -> str:
        """Resolve the configured name and validate its single push destination."""
        self._remote_url()
        return self._resolve_remote()

    def _remote_oid(self, target_ref: str) -> str | None:
        url = self._remote_url()
        result = self._git('ls-remote', '--refs', '--', url, target_ref, check=False, https_auth=url.startswith('https://'))
        if result.returncode:
            raise _ValidationError('remote の照合に失敗しました')
        rows = [line.split('\t') for line in result.stdout.splitlines()]
        exact = [row[0] for row in rows if len(row) == 2 and row[1] == target_ref]
        if len(exact) > 1:
            raise _ValidationError('remote の参照を一意に決められません')
        return exact[0] if exact else None

    def _send_target(self, new: str, target_ref: str, *, expected_remote: str | None = None) -> subprocess.CompletedProcess[str]:
        url = self._remote_url()
        lease = [f'--force-with-lease={target_ref}:{expected_remote}'] if expected_remote is not None else []
        return self._git('push', *lease, '--', url, f'{new}:{target_ref}', check=False,
                         https_auth=url.startswith('https://'), allow_hooks=True)

    def _push_target(self, new: str, target_ref: str) -> str | None:
        if self._send_target(new, target_ref).returncode:
            return None
        return self._remote_oid(target_ref)

    def _is_locked_local_npm_link(self, path: Path, index: dict) -> bool:
        """Recognize only an ignored npm link to its reviewed, in-tree local package."""
        assert self.worktree is not None
        parts = path.relative_to(self.worktree).parts
        if 'node_modules' not in parts:
            return False
        pos = parts.index('node_modules')
        package = parts[pos + 1:]
        if not (len(package) == 1 and not package[0].startswith('@') or
                len(package) == 2 and package[0].startswith('@')):
            return False
        project = self.worktree.joinpath(*parts[:pos])
        lock_name = (project / 'package-lock.json').relative_to(self.worktree).as_posix()
        lock_entry = index.get(lock_name)
        if lock_entry is None or lock_entry[0] not in {'100644', '100755'}:
            return False
        try:
            lock = json.loads(self._git('cat-file', 'blob', lock_entry[1]).stdout)
            entry = lock['packages']['/'.join(parts[pos:])]
            relative = entry['resolved']
            if entry.get('link') is not True or not isinstance(relative, str):
                return False
            rel = Path(relative)
            if rel.is_absolute() or rel.drive or ':' in relative:
                return False
            expected = (project / rel).resolve(strict=True)
            manifest = (expected / 'package.json').relative_to(self.worktree.resolve()).as_posix()
            if 'node_modules' in PurePosixPath(manifest).parts:
                return False
            return (index.get(manifest, (None,))[0] in {'100644', '100755'}
                    and path.is_dir() and path.resolve(strict=True) == expected)
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            return False

    def _internal_publication_link(self, path: Path, index: dict) -> bool:
        """Publication reads Git objects only. Never use this for cleanup."""
        assert self.worktree is not None
        try:
            target = path.resolve(strict=True)
            relative = target.relative_to(self.worktree)
            if not relative.parts or '.git' in (p.casefold() for p in relative.parts) or not target.is_dir():
                return False
            if not self._git('check-ignore', '-q', '--', relative.as_posix() + '/',
                             cwd=self.worktree, check=False).returncode:
                return True
            # pnpm hoists workspace members under the virtual store. Verify
            # the package name from the indexed manifest, never a linked file.
            parts = path.relative_to(self.worktree).parts
            # The virtual store may sit under a nested package (for example
            # apps/web/node_modules/.pnpm/node_modules/@scope/name), not only
            # at the worktree root.
            store = next((i for i in range(len(parts) - 2)
                          if parts[i:i + 3] == ('node_modules', '.pnpm', 'node_modules')), None)
            # The workspace file lives beside the nested package in this
            # repository (apps/web/pnpm-workspace.yaml), not at the root.
            workspace_files = {'pnpm-workspace.yaml'}
            if store:
                workspace_files.add('/'.join(parts[:store] + ('pnpm-workspace.yaml',)))
            if (store is None or not any(
                    index.get(name, (None,))[0] in {'100644', '100755'}
                    for name in workspace_files)):
                return False
            package = parts[store + 3:]
            if not (len(package) == 1 and not package[0].startswith('@')
                    or len(package) == 2 and package[0].startswith('@')):
                return False
            mode, oid = index.get((relative / 'package.json').as_posix(), (None, None))
            if mode not in {'100644', '100755'}:
                return False
            manifest = json.loads(self._git('cat-file', 'blob', oid).stdout)
            return isinstance(manifest, dict) and manifest.get('name') == '/'.join(package)
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
            return False

    def _source_issue(self) -> IntegrationResult | None:
        if self.worktree is None:
            return None
        inspection = self._inspect_worktree(include_ignored=False)
        return inspection if isinstance(inspection, IntegrationResult) else None

    def _safe_links(self):
        # Destructive cleanup needs the full inventory, including ignored files.
        inspection = self._inspect_worktree(include_ignored=True)
        return None if isinstance(inspection, IntegrationResult) else inspection

    def _inspect_worktree(self, *, include_ignored: bool):
        # Inspect directory entries without following any reparse point.
        assert self.worktree is not None

        def unverified(name):
            return IntegrationResult('awaiting_integration', f'作業元のリンクを確認できません: {name}',
                                     recovery='source_link')

        index = {}
        for entry in self._git('ls-files', '--stage', '-z', cwd=self.worktree).stdout.split('\0'):
            if entry:
                meta, name = entry.split('\t', 1)
                mode, oid, stage = meta.split()
                if stage != '0':
                    return IntegrationResult('awaiting_integration', f'作業元に未解決の競合があります: {name}',
                                             recovery='source_dirty')
                index[name] = (mode, oid)
        links = []
        ignored_modules = {}
        stack = [self.worktree]
        while stack:
            directory = stack.pop()
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if path == self.worktree / '.git':
                        continue
                    info = path.lstat()
                    reparse = bool(getattr(info, 'st_file_attributes', 0) & 0x400)
                    if stat.S_ISLNK(info.st_mode) or reparse:
                        name = path.relative_to(self.worktree).as_posix()
                        tracked = name in index
                        if tracked:
                            mode, oid = index[name]
                            if mode != '120000' or not stat.S_ISLNK(info.st_mode):
                                return unverified(name)
                            blob = self._git('cat-file', 'blob', oid).stdout
                            actual = os.readlink(path)
                            if os.name == 'nt':
                                actual = actual.removeprefix('\\\\?\\')
                                matches = os.path.normcase(os.path.normpath(actual)) == os.path.normcase(os.path.normpath(blob))
                            else:
                                matches = actual == blob
                            if not matches:
                                return unverified(name)
                        else:
                            # Publishing reads Git objects and never removes dependency
                            # links. An ignored link wholly inside the same ignored
                            # dependency tree cannot contribute to the commit. Do not
                            # pass thousands of these paths as Git command arguments.
                            parts = path.relative_to(self.worktree).parts
                            nested_dependency = 'node_modules' in parts[:-1]
                            if not include_ignored and nested_dependency:
                                modules = self.worktree.joinpath(*parts[:parts.index('node_modules') + 1])
                                if modules not in ignored_modules:
                                    rel = modules.relative_to(self.worktree).as_posix()
                                    ignored_modules[modules] = self._git(
                                        'check-ignore', '-q', '--', rel + '/', cwd=self.worktree, check=False,
                                    ).returncode == 0
                                if ignored_modules[modules]:
                                    try:
                                        resolved = path.resolve(strict=True)
                                    except (OSError, RuntimeError):
                                        return unverified(name)
                                    if resolved.is_relative_to(modules) and resolved.is_dir():
                                        continue
                            if not path.is_dir():
                                return unverified(name)
                            if self._git('check-ignore', '-q', '--', name, cwd=self.worktree, check=False).returncode:
                                return unverified(name)
                            if not include_ignored and self._internal_publication_link(path, index):
                                continue
                            if ((nested_dependency or path.name not in {'node_modules', 'venv', '.venv'})
                                    and not self._is_locked_local_npm_link(path, index)):
                                return unverified(name)
                        try:
                            resolved = path.resolve(strict=True)
                        except (OSError, RuntimeError):
                            return unverified(name)
                        links.append((path, (info.st_dev, info.st_ino, info.st_mode), resolved, tracked))
                    elif stat.S_ISDIR(info.st_mode):
                        stack.append(path)
        exclusions = [':(exclude,literal)' + p.relative_to(self.worktree).as_posix()
                      for p, _, _, tracked in links if not tracked]
        args = ['status', '--porcelain=v1', '-z', '--untracked-files=all']
        if include_ignored:
            args.append('--ignored')
        status = self._git(*args, '--', '.', *exclusions, cwd=self.worktree).stdout
        if status:
            if not include_ignored:
                entry = status.partition('\0')[0]
                return IntegrationResult('awaiting_integration', f'作業元に未保存の変更があります: {entry}',
                                         recovery='source_dirty')
            entries = [item for item in status.split('\0') if item]
            if any(not _is_disposable_cache_entry(item) for item in entries):
                return IntegrationResult('awaiting_cleanup', '作業場所に未保存のファイルがあります')
        return links

    def cleanup(self, remote_sha: str | None = None) -> IntegrationResult:
        try:
            with self._lock():
                return self._cleanup_locked(remote_sha)
        except (ValueError, OSError, subprocess.SubprocessError):
            return IntegrationResult('awaiting_cleanup', 'ロックまたは Git の検証に失敗しました')

    def _cleanup_locked(self, remote_sha: str | None = None) -> IntegrationResult:
        try:
            branch_ref, target_ref, trees = self._validate(require_worktree=False)
            target = self._oid(target_ref)
            tip = self._oid(branch_ref)
            if not target or not self._ancestor(self.reviewed_sha, target):
                return IntegrationResult('awaiting_cleanup', '作業が反映されていません', target)
            # A previously verified publication remains evidence when both
            # local and remote have advanced along its history. Never accept a
            # divergent or unpushed target, or a proof predating this review.
            if self.push:
                if (not remote_sha or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', remote_sha)
                        or not self._ancestor(self.reviewed_sha, remote_sha)
                        or not self._ancestor(remote_sha, target)
                        or self._remote_oid(target_ref) != target):
                    return IntegrationResult('awaiting_cleanup', 'push の証明がないか remote が変更されました', target)
                remote_sha = target
            if tip is not None and tip != self.reviewed_sha:
                return IntegrationResult('awaiting_cleanup', '作業ブランチが進みました', target)
            branch_users = [x for x in trees if x.get('branch') == branch_ref]
            matches = [x for x in trees if self.worktree is not None and Path(x['worktree']).resolve() == self.worktree.resolve()]
            if branch_users and (not matches or branch_users[0] is not matches[0]):
                return IntegrationResult('awaiting_cleanup', 'ブランチが別の worktree で使用中です', target)
            if matches:
                if Path(trees[0]['worktree']).resolve() == self.worktree.resolve() or matches[0].get('branch') != branch_ref:
                    return IntegrationResult('awaiting_cleanup', '作業場所の識別情報が変わりました', target)
                self._validate()
                links = self._safe_links()
                if links is None:
                    return IntegrationResult('awaiting_cleanup', '作業場所に未保存のファイルまたは未確認のリンクがあります', target)
                if self._oid(branch_ref) != tip or self._oid(target_ref) != target:
                    return IntegrationResult('awaiting_cleanup', 'ブランチが変更されました', target)
                removed_tracked = []
                for path, identity, target_path, tracked in links:
                    current = path.lstat()
                    if (current.st_dev, current.st_ino, current.st_mode) != identity or path.resolve() != target_path:
                        return IntegrationResult('awaiting_cleanup', 'リンクが変更されました', target)
                    if getattr(path, 'is_junction', lambda: False)():
                        os.rmdir(path)
                    else:
                        path.unlink()
                    if tracked:
                        removed_tracked.append(path.relative_to(self.worktree).as_posix())
                status = self._git('status', '--porcelain=v1', '-z', '--untracked-files=all', '--ignored', cwd=self.worktree).stdout
                expected = {f' D {name}' for name in removed_tracked}
                entries = [item for item in status.split('\0') if item]
                non_cache = {item for item in entries if not _is_disposable_cache_entry(item)}
                has_disposable_cache = len(non_cache) < len(entries)
                if non_cache != expected or self._oid(branch_ref) != tip or self._oid(target_ref) != target:
                    return IntegrationResult('awaiting_cleanup', 'リンク削除後に予期しない変更があります', target)
                args = ['worktree', 'remove'] + (['--force'] if (removed_tracked or has_disposable_cache) else []) + [str(self.worktree)]
                if self._git(*args, check=False).returncode:
                    return IntegrationResult('awaiting_cleanup', 'worktree を削除できません', target)
            elif self.worktree is not None and self.worktree.exists():
                return IntegrationResult('awaiting_cleanup', 'worktree のパスが使用中です', target)
            if tip is not None:
                if self._oid(target_ref) != target or self._git('update-ref', '-d', branch_ref, tip, check=False).returncode:
                    return IntegrationResult('awaiting_cleanup', 'ブランチが変更されました', target)
            return IntegrationResult('done', '片付け済み', target, remote_sha if self.push else None)
        except _ValidationError as exc:
            return IntegrationResult('awaiting_cleanup', str(exc), None)
        except (ValueError, OSError, subprocess.SubprocessError):
            return IntegrationResult('awaiting_cleanup', 'Git の検証または操作に失敗しました', None)
