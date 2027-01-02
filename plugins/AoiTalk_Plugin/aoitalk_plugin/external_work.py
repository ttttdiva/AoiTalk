from pathlib import Path
from uuid import UUID




def _uuid(value):
    from . import aoitalk_manage as manage
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise manage.ManageError('invalid_input') from None


async def aoitalk_external_work_report(repository_id: str | None = None, branch: str | None = None,
        registered_path: str | None = None, worktree: str | None = None,
        task_id: str | None = None, agent: str | None = None, state: str = 'working',
        summary: str | None = None, reviewed_sha: str | None = None,
        verification: str | None = None, work_id: str | None = None) -> dict:
    """Report external work or link a reported work_id to task_id (null clears link).

    Supply exactly one registered repository_id or registered_path. A link uses work_id;
    a report uses branch and optional worktree, agent, state, summary, reviewed SHA and verification.
    Implemented/awaiting_integration require current reviewed SHA, summary and verification.
    Access is subject to AoiTalk's existing owner and administrator checks.
    """
    from . import aoitalk_manage as manage
    try:
        if (repository_id is None) == (registered_path is None):
            raise manage.ManageError('invalid_input')
        rid = _uuid(repository_id) if repository_id is not None else None
        tid = _uuid(task_id) if task_id is not None else None
        wid = _uuid(work_id) if work_id is not None else None
        if wid is None:
            if not isinstance(branch, str) or not branch.strip() or state not in ('working', 'implemented', 'awaiting_integration'):
                raise manage.ManageError('invalid_input')
        async def perform(client):
            nonlocal rid
            if rid is None:
                _, rows, _ = await client.call('GET', '/api/apps/repositories')
                if not isinstance(rows, list):
                    raise manage.ManageError('invalid_response')
                target = Path(registered_path).resolve()
                matches = [row for row in rows if isinstance(row, dict) and isinstance(row.get('path'), str)
                           and Path(row['path']).resolve() == target and row.get('kind') != 'parent']
                if len(matches) != 1:
                    raise manage.ManageError('not_found')
                rid = _uuid(matches[0].get('id'))
            path = f'/api/apps/repositories/{rid}/external-work'
            if wid:
                path += f'/{wid}/link'
                body = {'task_id': tid}
            else:
                body = dict(branch=branch, worktree=worktree, task_id=tid, agent=agent, state=state,
                            summary=summary, reviewed_sha=reviewed_sha, verification=verification)
            _, data, _ = await client.call('POST', path, json=body)
            if not isinstance(data, dict):
                raise manage.ManageError('invalid_response')
            return {'ok': True, **{key: data[key] for key in ('id', 'repo_id', 'task_id', 'state', 'reviewed_sha') if key in data}}
        return await manage._session(perform)
    except manage.ManageError as exc:
        result = manage._error(exc)
        result.pop('detail', None)
        return result
