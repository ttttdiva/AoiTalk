"""Database side of a Muse reset; no binding or job rows are modified."""
from __future__ import annotations

import asyncio
import copy
from typing import Any, Mapping

from ..app_config_store import load_stored_app_config_sync, update_app_config_keys_sync

_TARGET = "remote_targets.muse"


async def read_muse_target(manager=None) -> Mapping[str, Any]:
    if manager is None:
        stored = await asyncio.to_thread(load_stored_app_config_sync)
    else:
        from ..app_config_store import GLOBAL_CONFIG_KEY
        from ..memory.models import AppConfigSetting
        from ..security.field_crypto import decrypt_json_secret_leaves

        def read():
            with manager.get_sync_session() as session:
                row = session.get(AppConfigSetting, GLOBAL_CONFIG_KEY)
                if row is None or not isinstance(row.value, dict):
                    raise RuntimeError("Muse target unavailable")
                return decrypt_json_secret_leaves(
                    copy.deepcopy(row.value), aad_prefix="app_config_settings.value"
                )
        stored = await asyncio.to_thread(read)
    targets = stored.get("remote_targets")
    target = targets.get("muse") if isinstance(targets, dict) else None
    if not isinstance(target, dict):
        raise RuntimeError("Muse target unavailable")
    return target


async def compare_and_swap_muse_target(before: Mapping[str, Any], after: Mapping[str, Any], manager=None) -> bool:
    """False means a definite mismatch; an exception is an uncertain result."""
    if manager is not None:
        from sqlalchemy import select

        from ..app_config_store import GLOBAL_CONFIG_KEY
        from ..memory.models import AppConfigSetting
        from ..security.field_crypto import decrypt_json_secret_leaves, encrypt_json_secret_leaves

        def cas():
            with manager.get_sync_session() as session:
                try:
                    row = session.execute(select(AppConfigSetting).where(
                        AppConfigSetting.key == GLOBAL_CONFIG_KEY
                    ).with_for_update()).scalar_one_or_none()
                    if row is None or not isinstance(row.value, dict):
                        return False
                    stored = decrypt_json_secret_leaves(
                        copy.deepcopy(row.value), aad_prefix="app_config_settings.value"
                    )
                    targets = stored.get("remote_targets")
                    if not isinstance(targets, dict) or targets.get("muse") != dict(before):
                        session.rollback()
                        return False
                    targets["muse"] = copy.deepcopy(dict(after))
                    row.value = encrypt_json_secret_leaves(
                        stored, aad_prefix="app_config_settings.value"
                    )
                    session.commit()
                    return True
                except Exception:
                    session.rollback()
                    raise
        return await asyncio.to_thread(cas)
    return await asyncio.to_thread(
        update_app_config_keys_sync,
        {_TARGET: dict(after)},
        expected_values={_TARGET: dict(before)},
        raise_on_error=True,
    )
