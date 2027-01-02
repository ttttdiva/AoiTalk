"""PC Bridge の手動接続で選べる、SNS アカウントの profile の候補。"""
from __future__ import annotations

from uuid import UUID

from ...services.pc_bridge_store import PcBridgeError


async def browser_profile_catalog(session, user_id: str) -> list[dict[str, str]]:
    """Local setup candidates only; the ordinary preview revalidates every pin.

    Reuse the same human/Project ACL, current Persona/account revision and
    provider-binding exclusions as manual Bridge connection, without secrets.
    """
    from sqlalchemy import select
    from ...memory.models import User, PlatformAccount, PlatformAccountRevision, Project
    from ...services.operations_service import OperationsService, OperationsError
    from ...services.media_bridge_connection import MediaBridgeConnectionService
    owner = UUID(user_id)
    user = await session.get(User, owner)
    if user is None or not user.is_active:
        raise PcBridgeError('bridge_owner_unavailable')
    actor = {'id': owner, 'role': user.role, 'actor_type': 'human'}
    operations = OperationsService()
    connection = MediaBridgeConnectionService(operations)
    accounts = (await session.scalars(select(PlatformAccount).where(
        PlatformAccount.owner_user_id == owner, PlatformAccount.platform.in_(['x', 'youtube']),
        PlatformAccount.account_type == 'profile').order_by(PlatformAccount.id).limit(256))).all()
    result = []
    def label(value):
        return ''.join(char for char in str(value or '') if ord(char) >= 32)[:200]
    for account in accounts:
        revision = await session.scalar(select(PlatformAccountRevision).where(
            PlatformAccountRevision.platform_account_id == account.id).order_by(PlatformAccountRevision.version.desc()).limit(1))
        if revision is None or account.persona_id is None:
            continue
        expected = {'owner_user_id': user_id, 'project_id': str(account.project_id) if account.project_id else None,
            'persona_id': str(account.persona_id), 'expected_account_revision_id': str(revision.id),
            'expected_account_revision_hash': revision.content_hash}
        try:
            _, _, _, _, snapshot = await connection._target(session, actor, account.id, expected)
        except OperationsError:
            continue
        project = await session.get(Project, account.project_id) if account.project_id else None
        result.append({'platform_account_id': str(account.id), 'service': account.platform,
            'display_name': label(revision.display_name), 'persona_name': label(snapshot['persona_display_name']),
            'project_name': label(project.name) if project else 'Personal'})
    return result
