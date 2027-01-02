"""Read-only discovery of Git work; no repository paths are accepted from clients."""
from pathlib import Path

from src.services.app_repository_service import RepositoryError, _git, _identity, read_git_status


def _run(repo, *args):
    result = _git(repo, *args)
    if result.returncode:
        raise RepositoryError('Git の作業情報を取得できません')
    return result.stdout


def discover_external_work(repo, card_branches=(), *, include_owned=False, default_branch=None):
    repo = Path(repo).resolve(strict=True)
    identity = _identity(repo)
    raw = _run(repo, 'worktree', 'list', '--porcelain', '-z')
    trees = []
    for record in raw.split('\0\0'):
        entry = dict(item.partition(' ')[::2] for item in record.split('\0') if item)
        if 'worktree' in entry:
            trees.append(entry)
    # A card in progress owns its branch, whether or not the checkout is there right now.
    owned = {}
    for card in card_branches:
        try:
            if _identity(Path(card['repository']).resolve(strict=True)) == identity:
                owned.setdefault(card['branch'], []).append(bool(card.get('other_owner')))
        except (OSError, ValueError, RepositoryError):
            continue
    branches = _run(repo, 'for-each-ref', '--format=%(refname:strip=2)', 'refs/heads').splitlines()
    target = None
    if default_branch:
        resolved = _git(repo, 'rev-parse', '--verify', 'refs/heads/' + default_branch + '^{commit}')
        target = resolved.stdout.strip() if resolved.returncode == 0 else None
    rows = []
    for index, tree in enumerate(trees):
        branch = tree.get('branch', '').removeprefix('refs/heads/') or None
        path = Path(tree['worktree']).resolve()
        if branch in branches:
            branches.remove(branch)
        matches = owned.get(branch, [])
        card_owned = bool(matches)
        if card_owned and not include_owned:
            continue
        row = _describe(repo, tree.get('HEAD'), branch, path, index == 0, branch is None)
        row['committed_change'] = committed_change(repo, target, row['sha'])
        row['card_owned'] = card_owned
        row['_other_owner'] = card_owned and all(matches)
        rows.append(row)
    for branch in branches:
        row = _describe(repo, 'refs/heads/' + branch, branch, None, False, False)
        row['committed_change'] = committed_change(repo, target, row['sha'])
        matches = owned.get(branch, [])
        row['card_owned'] = bool(matches)
        row['_other_owner'] = bool(matches) and all(matches)
        if row['card_owned'] and not include_owned:
            continue
        rows.append(row)
    return rows


def _describe(repo, revision, branch, worktree, primary, detached):
    result = _git(repo, 'show', '-s', '--format=%H%x00%aI%x00%an%x00%s', revision or 'HEAD')
    metadata = result.stdout.rstrip('\n').split('\0') if result.returncode == 0 else []
    if len(metadata) != 4:
        metadata = [None, None, None, None]
    dirty = None
    stat = ''
    if worktree is not None and worktree.is_dir():
        dirty = read_git_status(worktree)['dirty']
        # --no-ext-diff and --no-textconv prevent repository diff drivers executing.
        config = _run(worktree, 'config', '--list')
        filters = {line[len('filter.'):].split('=', 1)[0].rsplit('.', 1)[0]
                   for line in config.splitlines() if line.startswith('filter.') and '.' in line[len('filter.') :].split('=', 1)[0]}
        overrides = [arg for name in filters for arg in ('-c', f'filter.{name}.clean=', '-c', f'filter.{name}.process=', '-c', f'filter.{name}.required=false')]
        diff = _git(worktree, *overrides, 'diff', '--no-ext-diff', '--no-textconv', '--stat', 'HEAD', '--')
        stat = diff.stdout if diff.returncode == 0 else ''
    message = _git(repo, 'show', '-s', '--format=%B', revision or 'HEAD')
    return {'commit_message': message.stdout if message.returncode == 0 else '', 'branch': branch, 'worktree': str(worktree) if worktree else None,
            'primary': primary, 'detached': detached, 'dirty': dirty,
            'sha': metadata[0], 'committed_at': metadata[1], 'author': metadata[2],
            'summary': metadata[3], 'diff_stat': stat.strip()}


def committed_change(repo, target_sha, source_sha):
    """Measure immutable commits; None means unavailable, never an empty change."""
    if not target_sha or not source_sha:
        return None
    counts = _git(repo, 'rev-list', '--left-right', '--count', target_sha + '...' + source_sha)
    base = _git(repo, 'merge-base', target_sha, source_sha)
    if counts.returncode or base.returncode:
        return None
    try:
        behind, ahead = map(int, counts.stdout.split())
    except ValueError:
        return None
    base_sha = base.stdout.strip()
    diff = _git(repo, 'diff', '--numstat', '-z', '--no-ext-diff', '--no-textconv', base_sha, source_sha, '--')
    if diff.returncode:
        return None
    tokens = iter(diff.stdout.split('\0'))
    entries = []
    try:
        for token in tokens:
            if not token:
                continue
            added, deleted, path = token.split('\t', 2)
            old_path = None
            if not path:
                old_path, path = next(tokens), next(tokens)
            binary = added == '-' or deleted == '-'
            entries.append(dict(path=path, old_path=old_path, binary=binary,
                                additions=None if binary else int(added), deletions=None if binary else int(deleted)))
    except (ValueError, StopIteration):
        return None
    return dict(target_sha=target_sha, source_sha=source_sha, base_sha=base_sha, ahead=ahead, behind=behind,
                files=len(entries), additions=sum(e['additions'] or 0 for e in entries),
                deletions=sum(e['deletions'] or 0 for e in entries),
                binary_files=sum(e['binary'] for e in entries), entries=entries)
