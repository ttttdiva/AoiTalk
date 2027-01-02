"""Read HiAPI authorization from the global persisted configuration."""
import copy
import os
from dataclasses import replace

from ..app_config_store import GLOBAL_CONFIG_KEY
from ..memory.database import get_db_session
from ..memory.models import AppConfigSetting
from ..security.field_crypto import decrypt_json_secret_leaves
from .free_team_service import FreeTeamUnavailableError
from . import hiapi_campaign as campaign
from ..llm.route_billing import _get


async def check_authority(config, request, *, free):
    try:
        async with await get_db_session() as session:
            row = await session.get(AppConfigSetting, GLOBAL_CONFIG_KEY)
            if row is None or not isinstance(row.value, dict):
                raise ValueError('missing configuration')
            current = decrypt_json_secret_leaves(copy.deepcopy(row.value), aad_prefix='app_config_settings.value')
            if not isinstance(current, dict):
                raise ValueError('invalid configuration')
        key = os.getenv('HIAPI_API_KEY') or current.get('hiapi_api_key', '')
        current['hiapi_api_key'] = key
        if not isinstance(key, str) or not key.strip() or request.headers.get('authorization') != f'Bearer {key}':
            raise ValueError('credential mismatch')
        if key != _get(config, 'hiapi_api_key', ''):
            raise ValueError('stale credential')
        if free:
            now = campaign.utcnow()
            authoritative = campaign._settings(current, now)
            snapshot = campaign._settings(config, now)
            # The route marker is request-local, not a persisted setting.
            if (authoritative.reason or snapshot.reason or not campaign._safe_time(now, authoritative.end)
                    or replace(authoritative, marker=snapshot.marker) != snapshot):
                raise ValueError('stale campaign')
        elif _get(current, 'agent_jobs.provider_billing.hiapi') != 'paid':
            raise ValueError('paid permission revoked')
    except Exception:
        raise FreeTeamUnavailableError('hiapi_authority_unavailable') from None
